# SPDX-License-Identifier: Apache-2.0
<#
.SYNOPSIS
Install or update the Zarya Blood Windows Terminal fragment, or delete it with -Remove.
.PARAMETER Exe
Path to the installed Blood client. Defaults to out\zarya\zarya.exe under the project.
.PARAMETER Folder
Starting directory for the client. Defaults to the project root.
.PARAMETER To
Directory for zarya-blood.json. Defaults to the current user's Zarya Blood fragments folder.
.EXAMPLE
powershell -NoProfile -File core\shader\install.ps1 -Exe .\out\zarya\zarya.exe -Folder . -To .\preview
#>
param(
    [string]$Exe = (Join-Path $PSScriptRoot '..\..\out\zarya\zarya.exe'),
    [string]$Folder = (Split-Path (Split-Path $PSScriptRoot)),
    [string]$Font = 'Cascadia Mono',
    [ValidateRange(1, 200)][double]$Size = 12,
    [string]$To = (Join-Path $env:LOCALAPPDATA 'Microsoft\Windows Terminal\Fragments\Zarya Blood'),
    [switch]$Remove
)
$ErrorActionPreference = 'Stop'
$name = 'Zarya Blood'
$guid = '{b2436cd8-04bc-42a0-bc73-d54445503a49}'
$To = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($To)
$file = Join-Path $To 'zarya-blood.json'
$existing = Test-Path -LiteralPath $file
if ($existing) {
    $item = Get-Item -LiteralPath $file -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Expected a regular file at $file"
    }
    $old = [IO.File]::ReadAllText($file) | ConvertFrom-Json
    if (@($old.PSObject.Properties).Count -ne 1 -or $old.profiles -isnot [array] -or
        $old.profiles.Count -ne 1 -or $old.profiles[0].guid -ne $guid -or $old.profiles[0].name -ne $name) {
        throw "Refusing to change an unrelated fragment at $file"
    }
}
if ($Remove) {
    if ($existing) { Remove-Item -LiteralPath $file }
    return
}

$shader = Join-Path $PSScriptRoot 'zarya.hlsl'
foreach ($path in $Exe, $shader) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing file at $path" }
}
if (-not (Test-Path -LiteralPath $Folder -PathType Container)) { throw "Missing folder at $Folder" }
if ($shader.StartsWith('\\')) { throw 'Windows Terminal requires a local shader path.' }
$Exe = (Resolve-Path -LiteralPath $Exe).ProviderPath
$Folder = (Resolve-Path -LiteralPath $Folder).ProviderPath
$profileData = [ordered]@{
    guid                           = $guid
    name                           = $name
    commandline                    = '"' + $Exe + '"'
    startingDirectory              = $Folder
    environment                    = [ordered]@{ ZARYA_CRT = '1' }
    'experimental.pixelShaderPath' = $shader
    background                     = '#0D0B16'
    foreground                     = '#FFF1D6'
    font                           = [ordered]@{ face = $Font; size = $Size }
    intenseTextStyle               = 'bold'
    antialiasingMode               = 'grayscale'
    adjustIndistinguishableColors  = 'never'
    padding                        = '0'
    scrollbarState                 = 'hidden'
    opacity                        = 100
    useAcrylic                     = $false
}
$json = [ordered]@{ profiles = @($profileData) } | ConvertTo-Json -Depth 5
[IO.Directory]::CreateDirectory($To) | Out-Null
$temp = Join-Path $To ([IO.Path]::GetRandomFileName())
try {
    [IO.File]::WriteAllText($temp, $json, (New-Object Text.UTF8Encoding $false))
    if ($existing) { [IO.File]::Replace($temp, $file, [NullString]::Value) }
    else { [IO.File]::Move($temp, $file) }
} finally {
    if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
}
Write-Host "Installed $file"
Write-Host "Restart Windows Terminal and select $name. Keep the shader at $shader."
