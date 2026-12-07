# build_windows.ps1 — 在 Windows 上把 ucopy_server 打包成单文件 exe
#
# 产物: dist\UCopy-Server-windows-x64.exe
# 用法: powershell -ExecutionPolicy Bypass -File build_windows.ps1
#
# 说明:
#   - 纯标准库，不需要 pywin32
#   - HTTPS 需要 openssl；没有时服务器会自动以 HTTP 启动（日志里有提示）

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)

$py = $env:PYTHON
if (-not $py) { $py = "python" }

& $py -m PyInstaller --version | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Error "当前 Python 没有安装 pyinstaller：$py -m pip install pyinstaller"
    exit 1
}

if (Test-Path build) { Remove-Item -Recurse -Force build }
if (Test-Path dist) { Remove-Item -Recurse -Force dist }

& $py -m PyInstaller `
    --onefile `
    --name ucopy-server `
    --console `
    --add-data "ucopy_server/static;ucopy_server/static" `
    --collect-submodules ucopy_server `
    --noconfirm `
    ucopy_server/server.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$bin = Join-Path "dist" "ucopy-server.exe"
if (-not (Test-Path $bin)) {
    Write-Error "构建失败：$bin 不存在"
    exit 1
}
Move-Item $bin (Join-Path "dist" "UCopy-Server-windows-x64.exe") -Force
Write-Host "[done] dist\\UCopy-Server-windows-x64.exe"
Get-Item (Join-Path "dist" "UCopy-Server-windows-x64.exe") |
    Select-Object Name, Length
