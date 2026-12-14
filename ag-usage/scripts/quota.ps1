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

# Fallback without Python: reads only the usage cache, which is as fresh as the last scan
# (open T3's Usage page to refresh it). Python also reads T3's live provider-turn ledger.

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
# Quota is charged in proportion to token cost, so usage is weighed in USD-equivalent
# (see quota.py). These defaults mirror quota.py.
$WeeklyPoolUsd = 580.0
$FiveHourPoolUsd = 130.0
$Rates = @{ uncachedInput = 3.0; cachedInput = 0.15; cacheWrite = 3.0; output = 15.0 }
if (Test-Path $configPath) {
  try {
    $config = Get-Content $configPath -Raw | ConvertFrom-Json
    if ([double]$config.weeklyPoolUsd -gt 0) { $WeeklyPoolUsd = [double]$config.weeklyPoolUsd }
    if ([double]$config.fiveHourPoolUsd -gt 0) { $FiveHourPoolUsd = [double]$config.fiveHourPoolUsd }
    foreach ($key in @($Rates.Keys)) {
      $value = [double]$config.ratesPerMillion.$key
      if ($value -gt 0) { $Rates[$key] = $value }
    }
  } catch { }
}

function Find-Agy {
  $cmd = Get-Command agy.exe -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }

  $roots = @(
    (Join-Path (Get-T3Home) 'tools\antigravity-acp'),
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

function Read-UsageRecords {
  $path = Join-Path (Get-T3Home) 'userdata\usage-antigravity-cache-v1.json'
  if (-not (Test-Path $path)) { return $null }

  try {
    $json = Get-Content $path -Raw | ConvertFrom-Json
  } catch {
    return $null
  }
  if ($json.version -ne 1) { return $null }
  $seen = @{}
  $records = New-Object System.Collections.Generic.List[object]

  foreach ($db in $json.databases.PSObject.Properties) {
    $rows = $db.Value.c
    if ($null -eq $rows) { continue }
    foreach ($row in $rows) {
      $id = [string]$row[8]
      if ($seen.ContainsKey($id)) { continue }
      $seen[$id] = $true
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
      })
    }
  }

  return $records
}

function Sum-Window($records, [double]$startMs, [double]$endMs) {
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
    if ($record.t -ge $startMs -and $record.t -lt $endMs) {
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

# Local token history only covers Gemini usage: attribute it to the Gemini group(s),
# or to the first group if none is named that way.
$attributed = @()
for ($i = 0; $i -lt $groupList.Count; $i++) {
  if ([string]$groupList[$i].name -match '(?i)gemini') { $attributed += $i }
}
if ($attributed.Count -eq 0) { $attributed = @(0) }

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
    $personalEstimate = 0.0
    $personal = [pscustomobject]@{
      tokens        = 0.0
      uncachedInput = 0.0
      cachedInput   = 0.0
      cacheWrite    = 0.0
      output        = 0.0
      reasoning     = 0.0
      calls         = 0
    }
    $personalCost = 0.0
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
      if ($attributed -contains $groupIndex) {
        $personal = Sum-Window $records (To-Ms $start) (To-Ms $end)
        $personalSource = 'cache'
        $personalCost = (
          $personal.uncachedInput * $Rates.uncachedInput +
          $personal.cachedInput * $Rates.cachedInput +
          $personal.cacheWrite * $Rates.cacheWrite +
          $personal.output * $Rates.output
        ) / 1000000
        $personalEstimate = $personalCost / $capacity
        # One PC cannot have used more than the whole pool shows as used.
        $personalShare = [math]::Round([math]::Min($personalEstimate, $poolUsed), 6)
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
      personalEstimate = [math]::Round($personalEstimate, 6)
      personalCapped = ($personalEstimate -gt ($poolUsed + 1e-9))
      personalSource = $personalSource
      personal      = [pscustomobject]@{
        cost          = [math]::Round($personalCost, 4)
        tokens        = [long]$personal.tokens
        uncachedInput = [long]$personal.uncachedInput
        cachedInput   = [long]$personal.cachedInput
        cacheWrite    = [long]$personal.cacheWrite
        output        = [long]$personal.output
        reasoning     = [long]$personal.reasoning
        calls         = [int]$personal.calls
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
  ratesPerMillion    = $Rates
  usageSource        = if ($null -ne $records) { $records.Count } else { 0 }
  groups             = $groups
} | ConvertTo-Json -Depth 7
