[CmdletBinding()]
param(
    [string]$TargetDir = (Join-Path $env:USERPROFILE '.gemini\config\skills\codex-build')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$sourceRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$scriptsDir = Join-Path $TargetDir 'scripts'
$resourcesDir = Join-Path $TargetDir 'resources'

New-Item -ItemType Directory -Force -Path $TargetDir, $scriptsDir, $resourcesDir | Out-Null

Copy-Item -LiteralPath (Join-Path $sourceRoot 'SKILL.md') -Destination (Join-Path $TargetDir 'SKILL.md') -Force
Copy-Item -LiteralPath (Join-Path $sourceRoot 'PROMPT.txt') -Destination (Join-Path $TargetDir 'PROMPT.txt') -Force
Copy-Item -LiteralPath (Join-Path $sourceRoot 'scripts\handoff.py') -Destination (Join-Path $scriptsDir 'handoff.py') -Force
Copy-Item -LiteralPath (Join-Path $sourceRoot 'scripts\codex_worker.py') -Destination (Join-Path $scriptsDir 'codex_worker.py') -Force
Copy-Item -LiteralPath (Join-Path $sourceRoot 'resources\handoff-template.md') -Destination (Join-Path $resourcesDir 'handoff-template.md') -Force

Write-Output "Installed codex-build skill to: $TargetDir"
