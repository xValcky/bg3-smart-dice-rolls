# Builds dist\RealDiceCam\RealDiceCam.exe (one folder) with PyInstaller from the venv.
# Torch is not packaged: training runs from the sources (see [train] in config.ini).
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
& $py -m PyInstaller RealDiceCam.py --name RealDiceCam --onedir --windowed --noconfirm --clean `
    --exclude-module torch --exclude-module torchvision --exclude-module onnxscript `
    --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets `
    --exclude-module PySide6.QtPdf --exclude-module PySide6.Qt3DCore --exclude-module PySide6.QtQuick `
    --exclude-module matplotlib --exclude-module tkinter `
    --exclude-module tensorflow --exclude-module keras --exclude-module jax --exclude-module h5py `
    --exclude-module scipy --exclude-module pandas --exclude-module sklearn --exclude-module grpc `
    --exclude-module PIL --exclude-module lxml --exclude-module onnx --exclude-module IPython
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
Write-Host "Built: $PSScriptRoot\dist\RealDiceCam\RealDiceCam.exe"
