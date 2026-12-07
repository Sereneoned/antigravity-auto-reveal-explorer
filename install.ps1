<#
.SYNOPSIS
    Install or update the Auto-Reveal Explorer Antigravity plugin globally.
.DESCRIPTION
    Copies the plugin bundle into ~/.gemini/config/plugins/auto-reveal-explorer,
    pins the resolved Python interpreter in the installed hooks.json for reliable
    GUI execution, and runs the plugin health check (doctor).
#>
[CmdletBinding()]
param(
    [string]$PythonExe = "",
    [string]$PluginRoot = (Join-Path $env:USERPROFILE ".gemini\config\plugins\auto-reveal-explorer")
)

$ErrorActionPreference = "Stop"

$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SourcePluginDir = Join-Path $RepoDir "plugin"

if (-not (Test-Path $SourcePluginDir)) {
    throw "Source plugin directory not found: $SourcePluginDir"
}

if (-not $PythonExe) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) {
        $PythonExe = $cmd.Source
    } else {
        $PythonExe = "python"
    }
}

Write-Host "[1/4] Syncing plugin bundle -> $PluginRoot"
if (Test-Path $PluginRoot) {
    Remove-Item -Path $PluginRoot -Recurse -Force
}
New-Item -ItemType Directory -Path $PluginRoot -Force | Out-Null
Copy-Item -Path (Join-Path $SourcePluginDir "*") -Destination $PluginRoot -Recurse -Force

# Remove any __pycache__ copied accidentally
Get-ChildItem -Path $PluginRoot -Directory -Filter "__pycache__" -Recurse -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "[2/4] Pinning Python executable in installed hooks.json -> $PythonExe"
$HooksPath = Join-Path $PluginRoot "hooks.json"
$hooksObj = Get-Content -Path $HooksPath -Raw -Encoding UTF8 | ConvertFrom-Json
$quotedPy = if ($PythonExe -match '\s') { "`"$PythonExe`"" } else { $PythonExe }
$hookCmd = "$quotedPy scripts\hook_entry.py"

$spec = $hooksObj.'auto-reveal-explorer'
foreach ($h in $spec.PreInvocation) { $h.command = $hookCmd }
foreach ($g in $spec.PostToolUse) {
    foreach ($h in $g.hooks) { $h.command = $hookCmd }
}
foreach ($h in $spec.Stop) { $h.command = $hookCmd }

$hooksJson = $hooksObj | ConvertTo-Json -Depth 10
[System.IO.File]::WriteAllText($HooksPath, $hooksJson + "`n", (New-Object System.Text.UTF8Encoding($false)))

Write-Host "[3/4] Running doctor health check..."
$CliPath = Join-Path $PluginRoot "scripts\auto_reveal_cli.py"
& $PythonExe $CliPath doctor
if ($LASTEXITCODE -ne 0) {
    throw "Doctor health check failed with exit code $LASTEXITCODE"
}

Write-Host "[4/4] Done! Plugin installed at: $PluginRoot"
Write-Host "      Config file: $(Join-Path $env:USERPROFILE '.gemini\antigravity\plugin_data\auto-reveal-explorer\config.json')"
