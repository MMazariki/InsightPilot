# Install the local image service used by the Images page.
#
#   .\scripts\setup_imagegen.ps1            create .venv-imagegen and install the packages
#   .\scripts\setup_imagegen.ps1 -Models    also download the two models now (about 7 GB)
#
# Everything stays in the project folder: the environment in .venv-imagegen,
# downloads in models\ (both gitignored), so nothing large lands on C:.
# After this, the InsightPilot server starts the image service by itself
# (scripts\InsightPilot-Server.ps1); restart InsightPilot once.
param([switch]$Models)
$ErrorActionPreference = "Stop"

$Root = Split-Path $PSScriptRoot -Parent
$Venv = Join-Path $Root ".venv-imagegen"
$env:UV_CACHE_DIR = Join-Path $Root "models\.uv-cache"
$env:HF_HOME = Join-Path $Root "models\huggingface"
$env:TMP = Join-Path $Root "models\.tmp"; $env:TEMP = $env:TMP
New-Item -ItemType Directory -Force $env:TMP | Out-Null

Push-Location $Root
try {
    if (-not (Test-Path (Join-Path $Venv "Scripts\python.exe"))) {
        uv venv --python 3.12 $Venv
    }
    $py = Join-Path $Venv "Scripts\python.exe"
    # PyTorch with CUDA first, from PyTorch's own index (CUDA 12.6 works with
    # NVIDIA driver 560 and later); the default index has only CPU builds.
    uv pip install --python $py --index-url https://download.pytorch.org/whl/cu126 torch
    uv pip install --python $py -r imagegen\requirements.txt
    & (Join-Path $Venv "Scripts\python.exe") -c "import torch; print('torch', torch.__version__, 'CUDA', torch.cuda.is_available())"
    if ($Models) {
        & (Join-Path $Venv "Scripts\python.exe") -m imagegen.server --download
    }
} finally { Pop-Location }
Write-Host "Image service installed. Restart InsightPilot to start it." -ForegroundColor Green
