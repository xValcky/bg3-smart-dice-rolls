<#
Installs Real Dice Cam into Baldur's Gate 3:
  <bin>\xinput1_4.dll                 mod loader (o-negative proxy)
  <bin>\mods\real-dice-cam.dll        the mod
  <bin>\mods\real-dice-cam-mod.ini    dice-button position for mouse & keyboard
  <bin>\mods\RealDiceCam\             companion app (from companion\dist\RealDiceCam)

The installed app shares data\ and model\ with companion\ (photos of your rolls and
the trained model) and trains with companion\.venv + companion\train.py.

  powershell -ExecutionPolicy Bypass -File install.ps1 -GameBin "D:\Games\Baldurs Gate 3\bin"
#>
param(
    [string]$GameBin = "C:\Program Files (x86)\Steam\steamapps\common\Baldurs Gate 3\bin",
    [switch]$Uninstall
)
$ErrorActionPreference = 'Stop'
$repo = $PSScriptRoot
$mods = Join-Path $GameBin 'mods'

if (-not (Test-Path (Join-Path $GameBin 'bg3.exe')) -and -not (Test-Path (Join-Path $GameBin 'bg3_dx11.exe'))) {
    throw "BG3 not found in '$GameBin'. Pass the game's bin folder: -GameBin '...\Baldurs Gate 3\bin'"
}

if ($Uninstall) {
    Remove-Item (Join-Path $mods 'real-dice-cam.dll'), (Join-Path $mods 'real-dice-cam-mod.ini') -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $mods 'RealDiceCam') -Recurse -Force -ErrorAction SilentlyContinue
    $others = @(Get-ChildItem $mods -Filter *.dll -ErrorAction SilentlyContinue)
    if ($others.Count -eq 0) { Remove-Item (Join-Path $GameBin 'xinput1_4.dll') -ErrorAction SilentlyContinue }
    Write-Host "Real Dice Cam removed."
    return
}

if (Test-Path (Join-Path $mods 'smart-dice-rolls.dll')) {
    throw "Smart Dice Rolls (the original mod) is installed. Uninstall it first: both hook the same game function."
}

$dll = Join-Path $repo 'build\bin\Release\real-dice-cam.dll'
$proxy = Join-Path $repo 'build\bin\Release\xinput1_4.dll'
$app = Join-Path $repo 'companion\dist\RealDiceCam'
foreach ($p in @($dll, $proxy, (Join-Path $app 'RealDiceCam.exe'))) {
    if (-not (Test-Path $p)) { throw "Missing $p - build the DLL (cmake) and the app (companion\build_exe.ps1) first." }
}

New-Item -ItemType Directory -Force $mods | Out-Null
Copy-Item $proxy $GameBin -Force
Copy-Item $dll $mods -Force
$ini = Join-Path $mods 'real-dice-cam-mod.ini'
if (-not (Test-Path $ini)) { Copy-Item (Join-Path $repo 'installer\files\real-dice-cam-mod.ini') $ini }

$target = Join-Path $mods 'RealDiceCam'
# /MIR keeps the folder identical to the build, but never touches the local settings
robocopy $app $target /MIR /XF config.ini realdice.log /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE)" }

$cfg = Join-Path $target 'config.ini'
if (-not (Test-Path $cfg)) {
    $companion = Join-Path $repo 'companion'
    @"
[paths]
data = $companion\data
model = $companion\model

[train]
python = $companion\.venv\Scripts\python.exe
script = $companion\train.py
"@ | Set-Content -Path $cfg -Encoding utf8
}

Write-Host "Installed into $GameBin"
Write-Host "Remember: Steam Input must be OFF for BG3 (Steam > BG3 > Properties > Controller)."
