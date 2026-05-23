# ── Codex → OpenAI 代理启动脚本 (PowerShell) ────────
# 用法：
#   1. 复制 .env.example 为 .env 并填入 API Key
#   2. 在此目录运行 .\start.ps1

$envFile = Join-Path $PSScriptRoot ".env"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]*)=(.*)$') {
            [System.Environment]::SetEnvironmentVariable($matches[1].Trim(), $matches[2].Trim(), "Process")
        }
    }
    Write-Host "✅ 已加载 .env 配置" -ForegroundColor Green
} else {
    Write-Host "⚠️  未找到 .env 文件，请先复制 .env.example 为 .env 并填写 API Key" -ForegroundColor Yellow
    exit 1
}

# 检查 API Key
$apiKey = if ($env:API_KEY) { $env:API_KEY } else { $env:DEEPSEEK_API_KEY }
if (-not $apiKey -or $apiKey -eq "sk-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx") {
    Write-Host "❌ API_KEY 或 DEEPSEEK_API_KEY 未设置或仍为示例值，请编辑 .env 文件" -ForegroundColor Red
    exit 1
}

# 安装依赖（如果没装过）
if (-not (Get-Command uvicorn -ErrorAction SilentlyContinue)) {
    Write-Host "📦 正在安装 Python 依赖..." -ForegroundColor Cyan
    pip install -r (Join-Path $PSScriptRoot "requirements.txt") --quiet
}

$port = if ($env:PORT) { $env:PORT } else { "8080" }
Write-Host ""
Write-Host "🚀 代理启动中..." -ForegroundColor Cyan
Write-Host "   监听地址：http://127.0.0.1:$port/v1" -ForegroundColor White
Write-Host "   健康检查：http://127.0.0.1:$port/health" -ForegroundColor White
Write-Host ""
Write-Host "📋 Codex 配置（在另一个终端运行）：" -ForegroundColor Yellow
Write-Host "   `$env:OPENAI_API_KEY = 'any-string'"  -ForegroundColor DarkGray
Write-Host "   `$env:OPENAI_BASE_URL = 'http://127.0.0.1:$port/v1'" -ForegroundColor DarkGray
Write-Host "   codex" -ForegroundColor DarkGray
Write-Host ""

Set-Location $PSScriptRoot
python main.py
