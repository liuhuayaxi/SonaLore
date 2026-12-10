# Windows PowerShell turns native stderr into errors under 'Stop'; exit codes are checked instead.
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONUTF8 = '1'
& (Join-Path $Root '.venv\Scripts\python.exe') -m sonalore_app.service_control stop
if ($LASTEXITCODE) {
  if ([Environment]::UserInteractive) { Read-Host '按回车关闭窗口…' | Out-Null }
  exit 1
}
