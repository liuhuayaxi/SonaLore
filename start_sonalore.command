#!/bin/bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"
export SONALORE_START_EPOCH="${SONALORE_START_EPOCH:-$(date +%s)}"
export SONALORE_CLASSROOM_EDITION="${SONALORE_CLASSROOM_EDITION-${QWEN_ASR_CLASSROOM_EDITION:-1}}"

PORT="${SONALORE_PORT-${QWEN_ASR_PORT:-8765}}"
URL="http://127.0.0.1:${PORT}"
PYTHON="$SCRIPT_DIR/.venv/bin/python"
SERVER_PID=""

say_line() {
  printf '\n  %s\n' "$1"
}

finish() {
  code=$?
  if [ "$code" -ne 0 ]; then
    printf '\n启动失败（错误码 %s）。请保留本窗口中的信息。\n' "$code"
    if [ -t 0 ]; then
      read -r -p "按回车键关闭窗口…" _
    fi
  fi
}
trap finish EXIT
trap 'exit 0' INT TERM HUP

printf '\033c'
printf '╭──────────────────────────────────────╮\n'
printf '│        SonaLore 本地语音工作台       │\n'
printf '╰──────────────────────────────────────╯\n'

if [ ! -x "$PYTHON" ] || ! "$PYTHON" "$SCRIPT_DIR/scripts/check_environment.py" >/dev/null 2>&1; then
  say_line "首次运行：正在创建独立 Python 环境…"
  UV="${SONALORE_UV:-$(command -v uv || true)}"
  if [ -z "$UV" ] && [ -x "$HOME/.local/bin/uv" ]; then
    UV="$HOME/.local/bin/uv"
  fi
  if [ -z "$UV" ]; then
    echo "未找到 uv。请先安装：https://docs.astral.sh/uv/"
    exit 1
  fi
  if [ ! -x "$PYTHON" ]; then
    "$UV" venv --python 3.14 .venv
  fi
  REQUIREMENTS="$("$PYTHON" -m sonalore_app.model_setup requirements)"
  "$UV" pip install --python "$PYTHON" -r "$REQUIREMENTS"
fi

# Finder may launch without Homebrew on PATH.
READER_NODE="$(command -v node || true)"
if [ -z "$READER_NODE" ] && [ -x /opt/homebrew/bin/node ]; then
  READER_NODE=/opt/homebrew/bin/node
fi
if [ -n "$READER_NODE" ] && "$READER_NODE" -e "require('node:sqlite')" >/dev/null 2>&1; then
  export PATH="$(dirname "$READER_NODE"):$PATH"
  if ! "$READER_NODE" --input-type=module -e "import('./sharingnotes_local/hosting/src/mcp.js')" >/dev/null 2>&1; then
    say_line "首次运行：正在准备 Sharing Notes 的 MCP 组件…"
    if ! command -v npm >/dev/null 2>&1 || ! npm ci --prefix sharingnotes_local --ignore-scripts --no-audit --no-fund; then
      say_line "本地 MCP 组件暂未安装。可以稍后执行 npm ci --prefix sharingnotes_local。"
    fi
  fi
else
  say_line "本地 Sharing Notes 的 AI 和 MCP 需要 Node.js 22.13 或更高版本。"
fi


"$PYTHON" -m sonalore_app.recovery_start
"$PYTHON" -m sonalore_app.model_setup check

say_line "正在启动本地服务；模型将在点击转写时按需加载…"
"$PYTHON" -m sonalore_app.service_control start || {
  code=$?
  if [ "$code" -eq 130 ]; then
    say_line "启动已由停止命令取消。"
    exit 0
  fi
  exit "$code"
}
if [ "${WTP_NO_OPEN:-0}" != "1" ] && [ "${SONALORE_RESTART-${QWEN_ASR_RESTART:-0}}" != "1" ]; then
  if [ "$(uname -s)" = Darwin ]; then
    open "$URL"
  else
    # A server or container has no desktop browser; the service is running either way.
    xdg-open "$URL" >/dev/null 2>&1 || say_line "请在浏览器中打开 $URL"
  fi
fi
say_line "关闭本窗口不会中断录音或课程任务。停止服务请运行 stop_sonalore.command。"
