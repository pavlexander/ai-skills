[CmdletBinding()]
param(
  [switch]$Force,
  [switch]$All,
  [string]$SkillsDir,
  [ValidateSet('ag-usage', 'antigravity-usage')]
  [string]$Name = 'ag-usage'
)

$ErrorActionPreference = 'Stop'

$source = Join-Path $PSScriptRoot 'ag-usage'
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

$stage = Join-Path ([System.IO.Path]::GetTempPath()) ('ai-skills-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage -Force | Out-Null
Get-ChildItem -LiteralPath $source -Force | Copy-Item -Destination $stage -Recurse -Force

if ($Name -ne 'ag-usage') {
  $utf8 = New-Object System.Text.UTF8Encoding($false)
  $path = Join-Path $stage 'SKILL.md'
  $content = [System.IO.File]::ReadAllText($path)
  $content = $content -replace '(?m)^name:\s*ag-usage\s*$', "name: $Name"
  [System.IO.File]::WriteAllText($path, $content, $utf8)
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

$sourceSignature = Get-TreeSignature $stage
$installed = 0

try {
  foreach ($skillsRoot in $targets) {
    $target = Join-Path $skillsRoot $Name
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
    Get-ChildItem -LiteralPath $stage -Force | Copy-Item -Destination $target -Recurse -Force
    Write-Host "Installed: $target"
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
