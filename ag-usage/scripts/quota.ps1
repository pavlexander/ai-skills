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
$WeeklyPoolTokens = 1536000000
$FiveHourPoolTokens = $null
if (Test-Path $configPath) {
  try {
    $config = Get-Content $configPath -Raw | ConvertFrom-Json
    if ($null -ne $config.weeklyPoolTokens -and [long]$config.weeklyPoolTokens -gt 0) { $WeeklyPoolTokens = [long]$config.weeklyPoolTokens }
    if ($null -ne $config.fiveHourPoolTokens -and [long]$config.fiveHourPoolTokens -gt 0) {
      $FiveHourPoolTokens = [long]$config.fiveHourPoolTokens
    }
  } catch {
    # malformed config: keep the defaults
  }
}
# Older configs stored the previous default (weekly * 5 / 168) explicitly; treat it as unset.
if ($null -ne $FiveHourPoolTokens -and $FiveHourPoolTokens -eq [long][math]::Round($WeeklyPoolTokens * 5 / 168)) {
  $FiveHourPoolTokens = $null
}
# Measured once: inside the same windows the 5-hour bucket drained 1.65x as fast as the weekly
# one, so a 5-hour pool holds about weekly / 1.65 tokens (same as quota.py).
if ($null -eq $FiveHourPoolTokens) { $FiveHourPoolTokens = [long][math]::Round($WeeklyPoolTokens * 0.6) }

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

    $capacity = $WeeklyPoolTokens
    if ($bucket.window -eq '5h') { $capacity = $FiveHourPoolTokens }

    $poolUsed = 1 - $remaining
    $personalShare = 0.0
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
        if ($capacity -gt 0) {
          $personalShare = [math]::Round($personal.tokens / $capacity, 6)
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
      poolTokens    = $capacity
      personalShare = $personalShare
      personalSource = $personalSource
      # Only the cache could be read: anything after T3's last scan is missing.
      personalLowerBound = ($personalSource -ne 'none')
      skippedTurns  = $null
      personal      = [pscustomobject]@{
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
  weeklyPoolTokens   = $WeeklyPoolTokens
  fiveHourPoolTokens = $FiveHourPoolTokens
  usageSource        = if ($null -ne $records) { $records.Count } else { 0 }
  usageSources       = [pscustomobject]@{
    conversationDatabases = 0
    conversationCalls     = 0
    cacheCalls            = if ($null -ne $records) { $records.Count } else { 0 }
    ledgerTurns           = $null
  }
  groups             = $groups
} | ConvertTo-Json -Depth 7
