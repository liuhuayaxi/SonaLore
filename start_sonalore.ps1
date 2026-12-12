# SonaLore launcher for Windows. Double-click start_sonalore.bat, or run:
#   powershell -ExecutionPolicy Bypass -File start_sonalore.ps1
# Windows PowerShell turns native stderr into errors under 'Stop'; exit codes are checked instead.
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONUTF8 = '1'
if (-not $env:SONALORE_START_EPOCH) {
  $env:SONALORE_START_EPOCH = ([DateTimeOffset](Get-Process -Id $PID).StartTime.ToUniversalTime()).ToUnixTimeMilliseconds() / 1000.0
}
if ($null -eq $env:SONALORE_CLASSROOM_EDITION) {
  $env:SONALORE_CLASSROOM_EDITION = if ($env:QWEN_ASR_CLASSROOM_EDITION) { $env:QWEN_ASR_CLASSROOM_EDITION } else { '1' }
}
$Port = if ($env:SONALORE_PORT) { $env:SONALORE_PORT } else { '8765' }
$Url = "http://127.0.0.1:$Port"
$Python = Join-Path $Root '.venv\Scripts\python.exe'

function Say($Text) { Write-Host ""; Write-Host "  $Text" }

try {
  Write-Host '╭──────────────────────────────────────╮'
  Write-Host '│        SonaLore 本地语音工作台       │'
  Write-Host '╰──────────────────────────────────────╯'

  $ready = $false
  if (Test-Path -LiteralPath $Python) {
    & $Python (Join-Path $Root 'scripts\check_environment.py') *> $null
    $ready = ($LASTEXITCODE -eq 0)
  }
  if (-not $ready) {
    Say '首次运行：正在创建独立 Python 环境…'
    $Uv = if ($env:SONALORE_UV) { $env:SONALORE_UV } else { (Get-Command uv -ErrorAction SilentlyContinue).Source }
    if (-not $Uv -and (Test-Path -LiteralPath "$HOME\.local\bin\uv.exe")) { $Uv = "$HOME\.local\bin\uv.exe" }
    if (-not $Uv) { throw '未找到 uv。请先安装：https://docs.astral.sh/uv/' }
    if (-not (Test-Path -LiteralPath $Python)) { & $Uv venv --python 3.12 .venv; if ($LASTEXITCODE) { throw 'uv venv 失败' } }
    $Requirements = & $Python -m sonalore_app.model_setup requirements
    # The CUDA PyTorch wheels come from the PyTorch index named in the lock.
    & $Uv pip install --python $Python --index-strategy unsafe-best-match -r $Requirements
    if ($LASTEXITCODE) { throw '依赖安装失败' }
  }

  $Node = (Get-Command node -ErrorAction SilentlyContinue).Source
  if ($Node) {
    & $Node -e "require('node:sqlite')" *> $null
    if ($LASTEXITCODE -eq 0) {
      & $Node --input-type=module -e "import('./sharingnotes_local/hosting/src/mcp.js')" *> $null
      if ($LASTEXITCODE -ne 0) {
        Say '首次运行：正在准备 Sharing Notes 的 MCP 组件…'
        & npm ci --prefix sharingnotes_local --ignore-scripts --no-audit --no-fund
        if ($LASTEXITCODE) { Say '本地 MCP 组件暂未安装。可以稍后执行 npm ci --prefix sharingnotes_local。' }
      }
    } else { Say '本地 Sharing Notes 的 AI 和 MCP 需要 Node.js 22.13 或更高版本。' }
  } else { Say '本地 Sharing Notes 的 AI 和 MCP 需要 Node.js 22.13 或更高版本。' }

  & $Python -m sonalore_app.recovery_start
  if ($LASTEXITCODE) { throw '资料恢复未完成，请检查上面的错误信息。' }
  & $Python -m sonalore_app.model_setup check
  Say '正在启动本地服务；模型将在点击转写时按需加载…'
  & $Python -m sonalore_app.service_control start
  if ($LASTEXITCODE -eq 130) {
    Say '启动已由停止命令取消。'
    exit 0
  }
  if ($LASTEXITCODE) { throw "服务启动失败（错误码 $LASTEXITCODE），请查看 server.log" }
  if ($env:WTP_NO_OPEN -ne '1' -and $env:SONALORE_RESTART -ne '1') { Start-Process $Url }
  Say '关闭本窗口不会中断录音或课程任务。停止服务请运行 stop_sonalore.bat。'
} catch {
  Write-Host ""
  Write-Host "启动失败：$($_.Exception.Message)。请保留本窗口中的信息。"
  if ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected -and $env:WTP_NO_OPEN -ne '1') { Read-Host '按回车键关闭窗口…' | Out-Null }
  exit 1
}
