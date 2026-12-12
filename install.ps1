[CmdletBinding()]
param(
  [switch]$Force,
  [switch]$All,
  [string]$SkillsDir
)

$ErrorActionPreference = 'Stop'

$skillName = 'antigravity-usage-bars'
$source = Join-Path $PSScriptRoot $skillName
if (-not (Test-Path -LiteralPath (Join-Path $source 'SKILL.md'))) {
  throw "Skill folder not found: $source"
}

$homeDir = $env:USERPROFILE
if (-not $homeDir) { $homeDir = $HOME }

if ($All) {
  $targets = @(
    (Join-Path $homeDir '.agents\skills'),
    (Join-Path $homeDir '.claude\skills'),
    (Join-Path $homeDir '.gemini\config\skills')
  )
} elseif ($SkillsDir) {
  $targets = @([System.IO.Path]::GetFullPath($SkillsDir))
} else {
  $targets = @((Join-Path $homeDir '.agents\skills'))
}

function Get-TreeSignature {
  param([string]$Path)

  $files = Get-ChildItem -LiteralPath $Path -Recurse -File -Force | Sort-Object FullName
  $parts = foreach ($file in $files) {
    $relative = $file.FullName.Substring($Path.Length).TrimStart([char[]]@('\', '/'))
    $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
    "$relative|$hash"
  }
  return ($parts -join "`n")
}

$sourceSignature = Get-TreeSignature $source
$installed = 0

foreach ($skillsRoot in $targets) {
  $target = Join-Path $skillsRoot $skillName
  New-Item -ItemType Directory -Path $skillsRoot -Force | Out-Null

  $exists = Test-Path -LiteralPath $target
  if ($exists) {
    if ((Test-Path -LiteralPath $target -PathType Container) -and (Get-TreeSignature $target) -eq $sourceSignature) {
      Write-Host "Already installed and identical: $target"
      continue
    }

    if (-not $Force) {
      $answer = Read-Host "Target exists and differs: $target. Replace? [y/N]"
      if ($answer -notmatch '^(?i:y|yes)$') {
        Write-Host "Skipped: $target"
        continue
      }
    }

    Remove-Item -LiteralPath $target -Recurse -Force
  }

  New-Item -ItemType Directory -Path $target -Force | Out-Null
  Get-ChildItem -LiteralPath $source -Force | Copy-Item -Destination $target -Recurse -Force
  Write-Host "Installed: $target"
  $installed++
}

if ($installed -gt 0) {
  Write-Host ""
  Write-Host "Restart the agent session in T3 Code, then type `$antigravity-usage-bars."
}
