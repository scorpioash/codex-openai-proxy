#!/usr/bin/env bash
# ── Codex → OpenAI 代理启动脚本 (Linux/WSL2/macOS) ──
# 用法：
#   1. 复制 .env.example 为 .env 并填入 API Key
#   2. chmod +x start.sh && ./start.sh

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 加载 .env
if [ -f .env ]; then
    export $(grep -v '^#' .env | grep -v '^$' | xargs)
    echo "✅ 已加载 .env 配置"
else
    echo "⚠️  未找到 .env 文件，请先：cp .env.example .env  并填写 API Key"
    exit 1
fi

# 检查 API Key
API_KEY_VAL="${API_KEY:-$DEEPSEEK_API_KEY}"
if [ -z "$API_KEY_VAL" ] || [ "$API_KEY_VAL" = "sk-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" ]; then
    echo "❌ API_KEY 或 DEEPSEEK_API_KEY 未设置或仍为示例值，请编辑 .env 文件"
    exit 1
fi

# 安装依赖
if ! command -v uvicorn &>/dev/null; then
    echo "📦 正在安装 Python 依赖..."
    pip install -r requirements.txt -q
fi

PORT="${PORT:-8080}"
echo ""
echo "🚀 代理启动中..."
echo "   监听地址：http://127.0.0.1:${PORT}/v1"
echo "   健康检查：http://127.0.0.1:${PORT}/health"
echo ""
echo "📋 Codex 配置（另开终端）："
echo "   export OPENAI_API_KEY='any-string'"
echo "   export OPENAI_BASE_URL='http://127.0.0.1:${PORT}/v1'"
echo "   codex"
echo ""

python main.py
