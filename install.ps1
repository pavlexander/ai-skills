[CmdletBinding()]
param(
  [switch]$Force,
  [switch]$All,
  [string]$SkillsDir,
  [ValidateSet('ag-usage', 'antigravity-usage')]
  [string]$Name = 'ag-usage'
)

$ErrorActionPreference = 'Stop'

# config.json holds the user's pool calibration, so it is never overwritten and never
# counts as a difference between the installed copy and this repository.
$ConfigFile = 'config.json'

$source = Join-Path $PSScriptRoot 'ag-usage'
if (-not (Test-Path -LiteralPath (Join-Path $source 'SKILL.md'))) {
  throw "Skill folder not found: $source"
}

$homeDir = $env:USERPROFILE
if (-not $homeDir) { $homeDir = $HOME }

function Join-Segments([string]$Base, [string[]]$Segments) {
  foreach ($segment in $Segments) { $Base = Join-Path $Base $segment }
  return $Base
}

if ($All) {
  $targets = @(
    (Join-Segments $homeDir @('.agents', 'skills')),
    (Join-Segments $homeDir @('.claude', 'skills')),
    (Join-Segments $homeDir @('.gemini', 'config', 'skills'))
  )
} elseif ($SkillsDir) {
  if ($SkillsDir -eq '~' -or $SkillsDir -match '^~[\\/]') {
    $SkillsDir = Join-Path $homeDir $SkillsDir.Substring(1).TrimStart([char[]]@('\', '/'))
  }
  $targets = @([System.IO.Path]::GetFullPath($SkillsDir))
} else {
  $targets = @((Join-Segments $homeDir @('.agents', 'skills')))
}

$stage = Join-Path ([System.IO.Path]::GetTempPath()) ('ai-skills-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage -Force | Out-Null

function Get-TreeSignature {
  param([string]$Path, [switch]$IncludeConfig)

  $files = Get-ChildItem -LiteralPath $Path -Recurse -File -Force | Sort-Object FullName
  $parts = foreach ($file in $files) {
    $relative = $file.FullName.Substring($Path.Length).TrimStart([char[]]@('\', '/')) -replace '\\', '/'
    if (-not $IncludeConfig -and $relative -eq $ConfigFile) { continue }
    $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
    "$relative|$hash"
  }
  return ($parts -join "`n")
}

$installed = 0

try {
  Get-ChildItem -LiteralPath $source -Force | Copy-Item -Destination $stage -Recurse -Force
  Get-ChildItem -LiteralPath $stage -Recurse -Force -Directory -Filter '__pycache__' |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

  if ($Name -ne 'ag-usage') {
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $path = Join-Path $stage 'SKILL.md'
    $content = [System.IO.File]::ReadAllText($path)
    $content = $content -replace '(?m)^name:\s*ag-usage\s*$', "name: $Name"
    [System.IO.File]::WriteAllText($path, $content, $utf8)
  }

  $sourceSignature = Get-TreeSignature $stage

  foreach ($skillsRoot in $targets) {
    $target = Join-Path $skillsRoot $Name
    New-Item -ItemType Directory -Path $skillsRoot -Force | Out-Null

    $exists = Test-Path -LiteralPath $target
    $keptConfig = $null
    if ($exists) {
      if (Test-Path -LiteralPath $target -PathType Container) {
        if ((Get-TreeSignature $target) -eq $sourceSignature) {
          Write-Host "Already installed and identical: $target"
          continue
        }
        $existingConfig = Join-Path $target $ConfigFile
        if (Test-Path -LiteralPath $existingConfig -PathType Leaf) {
          $keptConfig = [System.IO.File]::ReadAllBytes($existingConfig)
        }
      }

      if (-not $Force) {
        if ([Console]::IsInputRedirected -or -not [Environment]::UserInteractive) {
          [Console]::Error.WriteLine("Target exists and differs: $target")
          [Console]::Error.WriteLine('Re-run with -Force to replace it.')
          exit 1
        }
        $answer = Read-Host "Target exists and differs: $target. Replace? [y/N]"
        if ($answer -notmatch '^(?i:y|yes)$') {
          Write-Host "Skipped: $target"
          continue
        }
      }
    }

    # Build the new copy next to the old one and swap, so a failed copy never leaves no skill.
    $incoming = Join-Path $skillsRoot ('.' + $Name + '.new-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    try {
      New-Item -ItemType Directory -Path $incoming -Force | Out-Null
      Get-ChildItem -LiteralPath $stage -Force | Copy-Item -Destination $incoming -Recurse -Force
      if ($null -ne $keptConfig) {
        [System.IO.File]::WriteAllBytes((Join-Path $incoming $ConfigFile), $keptConfig)
      }
      if ($exists) { Remove-Item -LiteralPath $target -Recurse -Force }
      Move-Item -LiteralPath $incoming -Destination $target
    } finally {
      if (Test-Path -LiteralPath $incoming) {
        Remove-Item -LiteralPath $incoming -Recurse -Force -ErrorAction SilentlyContinue
      }
    }

    Write-Host "Installed: $target"
    if ($null -ne $keptConfig) { Write-Host "  kept your existing $ConfigFile" }
    $installed++
  }
} finally {
  if (Test-Path -LiteralPath $stage) {
    Remove-Item -LiteralPath $stage -Recurse -Force
  }
}

if ($installed -gt 0) {
  Write-Host ""
  Write-Host "Restart the agent session in T3 Code, then type `$$Name."
}
