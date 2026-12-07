<#
.SYNOPSIS
    Uninstall the Auto-Reveal Explorer Antigravity plugin.
#>
[CmdletBinding()]
param(
    [switch]$PurgeData,
    [string]$PluginRoot = (Join-Path $env:USERPROFILE ".gemini\config\plugins\auto-reveal-explorer"),
    [string]$DataDir = (Join-Path $env:USERPROFILE ".gemini\antigravity\plugin_data\auto-reveal-explorer")
)

$ErrorActionPreference = "Stop"

if (Test-Path $PluginRoot) {
    Remove-Item -Path $PluginRoot -Recurse -Force
    Write-Host "Removed plugin directory: $PluginRoot"
} else {
    Write-Host "Plugin directory not found (already uninstalled): $PluginRoot"
}

if ($PurgeData) {
    if (Test-Path $DataDir) {
        Remove-Item -Path $DataDir -Recurse -Force
        Write-Host "Purged plugin data directory: $DataDir"
    }
} else {
    Write-Host "Preserved config/history at: $DataDir (pass -PurgeData to delete)"
}
