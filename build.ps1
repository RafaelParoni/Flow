# Gera o Flow.exe (PyInstaller) e o instalador Flow-Setup (Inno Setup 6)
$ErrorActionPreference = "Stop"

# Le a versao oficial de flow/__init__.py
$initContent = Get-Content "flow\__init__.py" -Raw
if ($initContent -match 'APP_VERSION\s*=\s*"([^"]+)"') {
    $appVersion = $Matches[1]
} else {
    throw "Nao foi possivel encontrar APP_VERSION em flow\__init__.py"
}

Write-Host "[1/2] Gerando Flow.exe v$appVersion com PyInstaller..." -ForegroundColor Cyan
python -m PyInstaller flow.spec --clean --noconfirm
if ($LASTEXITCODE -ne 0) {
    throw "Falha no PyInstaller. Certifique-se de ter rodado: pip install pyinstaller"
}

$isccCandidates = @(
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
)
$iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $iscc) {
    Write-Warning "ISCC.exe (Inno Setup 6) nao encontrado nos caminhos padrao."
    Write-Host "Abra o arquivo installer.iss manualmente no Inno Setup e clique em Compile." -ForegroundColor Yellow
    exit 0
}

Write-Host "[2/2] Gerando instalador Flow-Setup-v$appVersion.exe com Inno Setup..." -ForegroundColor Cyan
& $iscc "/DMyAppVersion=$appVersion" "installer.iss"
if ($LASTEXITCODE -ne 0) {
    throw "Falha ao compilar installer.iss"
}

Write-Host "Concluido! Instalador gerado: Output\Flow-Setup-v$appVersion.exe" -ForegroundColor Green
