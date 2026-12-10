# Windows PowerShell turns native stderr into errors under 'Stop'; exit codes are checked instead.
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONUTF8 = '1'
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
  Write-Host '未找到 .venv，SonaLore 可能尚未安装；请先运行 start_sonalore.bat。'
  exit 1
}
& $Python -m sonalore_app.service_control stop
if ($LASTEXITCODE) {
  if ([Environment]::UserInteractive) { Read-Host '按回车关闭窗口…' | Out-Null }
  exit 1
}
