$ErrorActionPreference = 'Stop'

# Prefer the Python reader when it is available: it can read T3's fresh
# provider-turn ledger instead of waiting for the usage cache to refresh.
$quotaPy = Join-Path $PSScriptRoot 'quota.py'
if (Test-Path -LiteralPath $quotaPy) {
  foreach ($candidate in 'python.exe', 'python3.exe', 'py.exe') {
    $python = Get-Command $candidate -ErrorAction SilentlyContinue
    if (-not $python) { continue }
    # Temporarily relax ErrorActionPreference so native stderr (e.g. Microsoft Store stub)
    # does not raise a terminating NativeCommandError in Windows PowerShell 5.1.
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
      $pythonRaw = & $python.Source $quotaPy 2>$null
      $pyExit = $LASTEXITCODE
    } finally {
      $ErrorActionPreference = $prevEap
    }
    $pythonOutput = ($pythonRaw -join "`n").Trim()
    if ($pyExit -eq 0 -and $pythonOutput) {
      $pythonOutput
      exit 0
    }
    # If real Python ran quota.py and returned a structured JSON error, surface it directly.
    if ($pythonOutput -match '^\s*\{\s*"error"\s*:') {
      $pythonOutput
      exit 1
    }
  }
}

# Fallback without Python: Windows PowerShell has no SQLite, so this reads only T3's usage cache,
# which is as fresh as T3's last Usage-page scan. quota.py also reads Antigravity's conversation
# databases and T3's provider-turn ledger. Every share from this path is flagged as a lower bound.

function Get-T3Home {
  if ($env:T3CODE_HOME) {
    $h = $env:T3CODE_HOME
    if ($h -eq '~' -or $h -match '^~[\\/]') {
      return Join-Path $env:USERPROFILE $h.Substring(1).TrimStart([char[]]@('\', '/'))
    }
    return $h
  }
  return Join-Path $env:USERPROFILE '.t3'
}

$configPath = Join-Path (Split-Path $PSScriptRoot -Parent) 'config.json'
# Quota is drained by token cost, so usage is weighed in USD-equivalent cost units per million
# tokens, calibrated in Dec 2026 (see quota.py). These defaults and rules mirror quota.py.
$WeeklyPoolUsd = 480.0
$FiveHourPoolUsd = $null
$FiveHourDrainRatio = 3.45
$Rates = [ordered]@{ uncachedInput = 3.0; cachedInput = 0.09; cacheWrite = 3.0; output = 15.0 }
# Values shipped by an earlier, reverted version (installers keep config.json): treated as unset.
$LegacyWeeklyPoolUsd = 580.0
$LegacyFiveHourPoolUsd = 130.0
$LegacyCachedRate = 0.15

# A finite number > 0 (or >= 0 with -AllowZero), else $null.
function Get-ConfigNumber($value, [switch]$AllowZero) {
  if ($null -eq $value -or $value -is [bool]) { return $null }
  $number = 0.0
  if (-not [double]::TryParse([string]$value, [System.Globalization.NumberStyles]::Float,
      [System.Globalization.CultureInfo]::InvariantCulture, [ref]$number)) { return $null }
  if ([double]::IsNaN($number) -or [double]::IsInfinity($number)) { return $null }
  if ($number -lt 0 -or (-not $AllowZero -and $number -eq 0)) { return $null }
  return $number
}

if (Test-Path $configPath) {
  try {
    $config = Get-Content $configPath -Raw | ConvertFrom-Json
    # The token-based keys of older versions (weeklyPoolTokens, fiveHourPoolTokens) are ignored.
    $value = Get-ConfigNumber $config.weeklyPoolUsd
    if ($null -ne $value -and $value -ne $LegacyWeeklyPoolUsd) { $WeeklyPoolUsd = $value }
    $value = Get-ConfigNumber $config.fiveHourPoolUsd
    if ($null -ne $value -and $value -ne $LegacyFiveHourPoolUsd) { $FiveHourPoolUsd = $value }
    if ($config.ratesPerMillion -is [System.Management.Automation.PSCustomObject]) {
      foreach ($key in @($Rates.Keys)) {
        $value = Get-ConfigNumber $config.ratesPerMillion.$key -AllowZero
        if ($null -ne $value -and -not ($key -eq 'cachedInput' -and $value -eq $LegacyCachedRate)) { $Rates[$key] = $value }
      }
    }
  } catch {
    # malformed config: keep the defaults
  }
}
# The same spend moved the 5-hour bucket 3.45x as much as the weekly one.
if ($null -eq $FiveHourPoolUsd) { $FiveHourPoolUsd = [math]::Round($WeeklyPoolUsd / $FiveHourDrainRatio, 2) }

function Get-UsageCost($sum) {
  # Reasoning is part of output, so it is not priced again.
  return ($sum.uncachedInput * $Rates.uncachedInput + $sum.cachedInput * $Rates.cachedInput +
    $sum.cacheWrite * $Rates.cacheWrite + $sum.output * $Rates.output) / 1000000
}

function Find-Agy {
  $cmd = Get-Command agy.exe -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }

  $roots = @(
    (Join-Path (Get-T3Home) 'tools\antigravity-acp'),
    (Join-Path $env:LOCALAPPDATA 'agy\bin'),
    (Join-Path $env:LOCALAPPDATA 'Programs\antigravity')
  )

  foreach ($root in $roots) {
    if (-not (Test-Path $root)) { continue }
    $found = Get-ChildItem -Path $root -Recurse -Filter 'agy.exe' -ErrorAction SilentlyContinue |
      Sort-Object LastWriteTime -Descending |
      Select-Object -First 1
    if ($found) { return $found.FullName }
  }

  return $null
}

function Parse-Iso([string]$value) {
  if (-not $value) { return $null }
  return [datetime]::Parse(
    $value,
    [System.Globalization.CultureInfo]::InvariantCulture,
    [System.Globalization.DateTimeStyles]::RoundtripKind
  ).ToUniversalTime()
}

function To-Ms([datetime]$value) {
  return ([datetimeoffset]$value).ToUnixTimeMilliseconds()
}

# Which quota group a model draws from (same rules as quota.py).
function Get-ModelFamily([string]$name) {
  if ($name -match '(?i)claude|gpt') { return 'claude-gpt' }
  return 'gemini'
}

function Get-GroupFamily([string]$name) {
  if ($name -match '(?i)gemini') { return 'gemini' }
  if ($name -match '(?i)claude|gpt') { return 'claude-gpt' }
  return $null
}

function Read-UsageRecords {
  $path = Join-Path (Get-T3Home) 'userdata\usage-antigravity-cache-v1.json'
  if (-not (Test-Path $path)) { return $null }

  try {
    $json = Get-Content $path -Raw | ConvertFrom-Json
  } catch {
    return $null
  }
  if ($json.version -ne 1) { return $null }
  $strings = @($json.strings)
  $seen = @{}
  $records = New-Object System.Collections.Generic.List[object]

  foreach ($db in $json.databases.PSObject.Properties) {
    $rows = $db.Value.c
    if ($null -eq $rows) { continue }
    foreach ($row in $rows) {
      # "antigravity:11:<response id>": keep the bare id, as quota.py does.
      $id = ([string]$row[8]).Split(':')[-1]
      if ($seen.ContainsKey($id)) { continue }
      $seen[$id] = $true
      $model = ''
      if ($row[1] -is [int] -or $row[1] -is [long]) {
        $modelIndex = [int]$row[1]
        if ($modelIndex -ge 0 -and $modelIndex -lt $strings.Count) { $model = [string]$strings[$modelIndex] }
      }
      $uncached = [double]$row[3]
      $cached = [double]$row[4]
      $cacheWrite = [double]$row[5]
      $output = [double]$row[6]
      $reasoning = [double]$row[7]
      $records.Add([pscustomobject]@{
        t          = [double]$row[0]
        input      = $uncached
        cached     = $cached
        cacheWrite = $cacheWrite
        output     = $output
        reasoning  = $reasoning
        total      = $uncached + $cached + $cacheWrite + $output
        family     = Get-ModelFamily $model
      })
    }
  }

  return $records
}

function Sum-Window($records, [double]$startMs, [double]$endMs, [string]$family) {
  $sum = [pscustomobject]@{
    tokens        = 0.0
    uncachedInput = 0.0
    cachedInput   = 0.0
    cacheWrite    = 0.0
    output        = 0.0
    reasoning     = 0.0
    calls         = 0
  }
  if ($null -eq $records) { return $sum }

  foreach ($record in $records) {
    if ($record.family -eq $family -and $record.t -ge $startMs -and $record.t -lt $endMs) {
      $sum.tokens += $record.total
      $sum.uncachedInput += $record.input
      $sum.cachedInput += $record.cached
      $sum.cacheWrite += $record.cacheWrite
      $sum.output += $record.output
      $sum.reasoning += $record.reasoning
      $sum.calls++
    }
  }

  return $sum
}

$exe = Find-Agy
if (-not $exe) {
  [pscustomobject]@{
    error = 'agy.exe not found. Install Antigravity or enable the Antigravity provider in T3 Code.'
  } | ConvertTo-Json -Depth 4
  exit 1
}

function Invoke-AgyOnce([string]$ExePath, [bool]$StripSsh) {
  $saved = @{}
  $sshKeys = @('SSH_CONNECTION', 'SSH_CLIENT', 'SSH_TTY')
  $prevEap = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try {
    if ($StripSsh) {
      foreach ($k in $sshKeys) {
        $saved[$k] = [Environment]::GetEnvironmentVariable($k, 'Process')
        [Environment]::SetEnvironmentVariable($k, $null, 'Process')
      }
    }
    $out = & $ExePath usage --json 2>&1
    $code = $LASTEXITCODE
  } finally {
    if ($StripSsh) {
      foreach ($k in $sshKeys) {
        [Environment]::SetEnvironmentVariable($k, $saved[$k], 'Process')
      }
    }
    $ErrorActionPreference = $prevEap
  }
  $stdout = ($out | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] }) -join "`n"
  $stderr = ($out | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] } | ForEach-Object { $_.ToString() }) -join "`n"
  return [pscustomobject]@{ ExitCode = $code; StdOut = $stdout; StdErr = $stderr }
}

$hasSsh = [bool]($env:SSH_CONNECTION -or $env:SSH_CLIENT -or $env:SSH_TTY)
$isAgShell = [bool]($env:ANTIGRAVITY_AGENT -or ($env:SSH_CONNECTION -and ($env:SSH_CONNECTION.Trim().StartsWith('127.0.0.1 0 ') -or $env:SSH_CONNECTION.Trim().StartsWith('::1 0 '))))
$stripFirst = $hasSsh -and $isAgShell
$res = Invoke-AgyOnce $exe $stripFirst
if ($res.ExitCode -ne 0 -and $hasSsh -and -not $stripFirst) {
  $res = Invoke-AgyOnce $exe $true
}
if ($res.ExitCode -ne 0) {
  $detail = (($res.StdErr, $res.StdOut) | Where-Object { $_ -and $_.Trim() } | Select-Object -First 1)
  $firstLine = if ($detail) { ($detail.Trim() -split "`r?`n")[0] } else { '' }
  $suffix = if ($firstLine) { ": $firstLine" } else { '' }
  [pscustomobject]@{
    error = "agy usage exited with code $($res.ExitCode)$suffix"
  } | ConvertTo-Json -Depth 4
  exit 1
}

$text = $res.StdOut
$startIndex = $text.IndexOf('{')
$endIndex = $text.LastIndexOf('}')
if ($startIndex -lt 0 -or $endIndex -le $startIndex) {
  [pscustomobject]@{
    error = 'agy usage did not return JSON. Sign in to Antigravity and try again.'
  } | ConvertTo-Json -Depth 4
  exit 1
}

$data = $text.Substring($startIndex, $endIndex - $startIndex + 1) | ConvertFrom-Json
$records = Read-UsageRecords
$groups = @()

$groupList = @($data.command.data.groups)
if ($groupList.Count -eq 0) {
  [pscustomobject]@{
    error = 'agy usage returned no quota groups. Sign in to Antigravity and try again.'
  } | ConvertTo-Json -Depth 4
  exit 1
}

# Each group gets the calls of its own models. If no group is named after Gemini, the first one
# takes the Gemini calls (they are nearly all of the local history).
$families = @{}
for ($i = 0; $i -lt $groupList.Count; $i++) {
  $families[$i] = Get-GroupFamily ([string]$groupList[$i].name)
}
if (-not ($families.Values -contains 'gemini')) { $families[0] = 'gemini' }
# A non-Gemini group with no local calls at all shows the pool only, rather than "0% yours".
$seenFamilies = @{}
if ($null -ne $records) { foreach ($record in $records) { $seenFamilies[$record.family] = $true } }
foreach ($key in @($families.Keys)) {
  if ($families[$key] -and $families[$key] -ne 'gemini' -and -not $seenFamilies.ContainsKey($families[$key])) {
    $families[$key] = $null
  }
}

for ($groupIndex = 0; $groupIndex -lt $groupList.Count; $groupIndex++) {
  $group = $groupList[$groupIndex]
  $windows = @()

  foreach ($bucket in $group.buckets) {
    $remaining = [math]::Min([math]::Max([double]$bucket.remaining_fraction, 0.0), 1.0)
    $disabled = [bool]($bucket.disabled -eq $true)
    $reset = $null
    if ($bucket.reset_time) {
      if ($bucket.reset_time -is [datetime]) {
        $reset = $bucket.reset_time.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
      } else {
        $reset = [string]$bucket.reset_time
      }
    }

    $capacity = $WeeklyPoolUsd
    if ($bucket.window -eq '5h') { $capacity = $FiveHourPoolUsd }

    $poolUsed = 1 - $remaining
    $personalShare = 0.0
    $personalCost = 0.0
    $personal = [pscustomobject]@{
      tokens        = 0.0
      uncachedInput = 0.0
      cachedInput   = 0.0
      cacheWrite    = 0.0
      output        = 0.0
      reasoning     = 0.0
      calls         = 0
    }
    $personalSource = 'none'
    $windowStart = $null
    $windowEnd = $null

    if (-not $disabled) {
      $end = Parse-Iso $reset
      if ($null -eq $end) { $end = (Get-Date).ToUniversalTime() }
      if ($bucket.window -eq '5h') {
        $start = $end.AddHours(-5)
      } else {
        $start = $end.AddDays(-7)
      }
      $windowStart = $start.ToString('yyyy-MM-ddTHH:mm:ssZ')
      $windowEnd = $end.ToString('yyyy-MM-ddTHH:mm:ssZ')
      $family = $families[$groupIndex]
      if ($family -and $null -ne $records) {
        $personal = Sum-Window $records (To-Ms $start) (To-Ms $end) $family
        $personalSource = 'cache'
        $personalCost = Get-UsageCost $personal
        # Not capped here: the card caps the shown share at the pool's used fraction.
        if ($capacity -gt 0) {
          $personalShare = [math]::Round($personalCost / $capacity, 6)
        }
      }
    }

    $windows += [pscustomobject]@{
      window        = [string]$bucket.window
      remaining     = $remaining
      used          = $poolUsed
      disabled      = $disabled
      resetsAt      = $reset
      windowStart   = $windowStart
      windowEnd     = $windowEnd
      poolUsd       = $capacity
      personalShare = $personalShare
      personalSource = $personalSource
      # Only the cache could be read: anything after T3's last scan is missing.
      personalLowerBound = ($personalSource -ne 'none')
      skippedTurns  = $null
      personal      = [pscustomobject]@{
        cost          = [math]::Round($personalCost, 4)
        tokens        = [long]$personal.tokens
        uncachedInput = [long]$personal.uncachedInput
        cachedInput   = [long]$personal.cachedInput
        cacheWrite    = [long]$personal.cacheWrite
        output        = [long]$personal.output
        reasoning     = [long]$personal.reasoning
        calls         = [int]$personal.calls
        turns         = 0
      }
    }
  }

  $groups += [pscustomobject]@{
    name    = [string]$group.name
    windows = $windows
  }
}

[pscustomobject]@{
  checkedAt          = (Get-Date).ToUniversalTime().ToString('o')
  weeklyPoolUsd      = $WeeklyPoolUsd
  fiveHourPoolUsd    = $FiveHourPoolUsd
  ratesPerMillion    = [pscustomobject]$Rates
  usageSource        = if ($null -ne $records) { $records.Count } else { 0 }
  usageSources       = [pscustomobject]@{
    conversationDatabases = 0
    conversationCalls     = 0
    cacheCalls            = if ($null -ne $records) { $records.Count } else { 0 }
    ledgerTurns           = $null
  }
  groups             = $groups
} | ConvertTo-Json -Depth 7
