# Regenerates the hashed lock files in requirements/ from pyproject.toml.
# Usage (from the repo root):  .\scripts\lock.ps1           # keep current pins where possible
#                              .\scripts\lock.ps1 -Upgrade  # bump everything to latest
param([switch]$Upgrade)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

$uv = ".venv\Scripts\uv.exe"
if (-not (Test-Path $uv)) { throw "uv not found. Run: .venv\Scripts\python -m pip install -e .[dev]" }

$common = @("pip", "compile", "pyproject.toml", "--generate-hashes",
            "--python-version", "3.14", "--python-platform", "x86_64-pc-windows-msvc",
            "--no-header", "--quiet")
if ($Upgrade) { $common += "--upgrade" }

& $uv @common -o requirements/runtime.txt
& $uv @common --extra dev -o requirements/dev.txt
& $uv @common --extra build -o requirements/build.txt
Write-Host "Lock files updated in requirements/"
