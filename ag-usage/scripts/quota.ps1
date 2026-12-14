$ErrorActionPreference = 'Stop'

# Prefer the Python reader when it is available: it can read T3's fresh
# provider-turn ledger instead of waiting for the usage cache to refresh.
$python = Get-Command python.exe -ErrorAction SilentlyContinue
if (-not $python) { $python = Get-Command python -ErrorAction SilentlyContinue }
$quotaPy = Join-Path $PSScriptRoot 'quota.py'
if ($python -and (Test-Path -LiteralPath $quotaPy)) {
  $pythonOutput = & $python.Source $quotaPy 2>$null
  if ($LASTEXITCODE -eq 0 -and $pythonOutput) {
    $pythonOutput
    exit 0
  }
}

$configPath = Join-Path (Split-Path $PSScriptRoot -Parent) 'config.json'
$WeeklyPoolTokens = 1536000000
$FiveHourPoolTokens = 45714286
if (Test-Path $configPath) {
  $config = Get-Content $configPath -Raw | ConvertFrom-Json
  if ($null -ne $config.weeklyPoolTokens) { $WeeklyPoolTokens = [long]$config.weeklyPoolTokens }
  if ($null -ne $config.fiveHourPoolTokens) {
    $FiveHourPoolTokens = [long]$config.fiveHourPoolTokens
  } else {
    $FiveHourPoolTokens = [long]([math]::Round($WeeklyPoolTokens * 5 / 168))
  }
}

function Find-Agy {
  $cmd = Get-Command agy.exe -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }

  $roots = @(
    (Join-Path $env:USERPROFILE '.t3\tools\antigravity-acp'),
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
  $path = Join-Path $env:USERPROFILE '.t3\userdata\usage-antigravity-cache-v1.json'
  if (-not (Test-Path $path)) { return $null }

  $json = Get-Content $path -Raw | ConvertFrom-Json
  $seen = @{}
  $records = New-Object System.Collections.Generic.List[object]

  foreach ($db in $json.databases.PSObject.Properties) {
    $rows = $db.Value.c
    if ($null -eq $rows) { continue }
    foreach ($row in $rows) {
      $id = [string]$row[8]
      if ($seen.ContainsKey($id)) { continue }
      $seen[$id] = $true
      $input = [double]$row[3]
      $cached = [double]$row[4]
      $cacheWrite = [double]$row[5]
      $output = [double]$row[6]
      $reasoning = [double]$row[7]
      $records.Add([pscustomobject]@{
        t          = [double]$row[0]
        input      = $input
        cached     = $cached
        cacheWrite = $cacheWrite
        output     = $output
        reasoning  = $reasoning
        total      = $input + $cached + $cacheWrite + $output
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

$raw = & $exe usage --json 2>$null
if ($LASTEXITCODE -ne 0) {
  [pscustomobject]@{
    error = "agy usage exited with code $LASTEXITCODE"
  } | ConvertTo-Json -Depth 4
  exit 1
}

$text = ($raw -join "`n")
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

foreach ($group in $data.command.data.groups) {
  $windows = @()

  foreach ($bucket in $group.buckets) {
    $remaining = [double]$bucket.remaining_fraction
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
      $personal = Sum-Window $records (To-Ms $start) (To-Ms $end)
      if ($capacity -gt 0) {
        $personalShare = [math]::Round($personal.tokens / $capacity, 6)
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
      personal      = [pscustomobject]@{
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
  weeklyPoolTokens   = $WeeklyPoolTokens
  fiveHourPoolTokens = $FiveHourPoolTokens
  usageSource        = $records.Count
  groups             = $groups
} | ConvertTo-Json -Depth 7
