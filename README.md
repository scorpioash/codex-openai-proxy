# Codex → OpenAI API Proxy (Codex 通用协议转译代理)

将 **OpenAI Codex** 的 `/v1/responses` 请求实时转译成标准 `/v1/chat/completions` 格式。无论上游是 DeepSeek、SiliconFlow、月之暗面 Kimi、阿里百炼 Qwen、智谱 GLM、Groq，还是任何第三方 API 中转站，都可以完美作为上游驱动 Codex。

```
Codex ──POST /v1/responses──▶ [本代理:8080] ──POST /v1/chat/completions──▶ 任意 OpenAI 兼容后端/中转站
       ◀── SSE (Responses格式)──            ◀── SSE (Chat格式)────────────
```

---

## 特性

- ⚡ **超轻量、低延迟**：基于 FastAPI 异步架构，极致响应性能。
- 🛠️ **完整协议适配**：支持双向流式与非流式传输、Tool Calling（工具调用）的高效双向转译。
- 🧠 **深度思考支持**：当 Codex 请求带 `reasoning.effort` 时，自动路由至指定的推理模型（如 DeepSeek-R1 / O1 等），并无缝透传推理思维链。
- 🔌 **完美向后兼容**：同时兼容旧版 `DEEPSEEK_` 命名的环境变量和全新通用的 `API_KEY`/`BASE_URL` 配置。

---

## 快速开始

### 1. 配置 API 环境变量

```bash
cp .env.example .env
# 编辑 .env，填入你的 API Key 和上游地址
```

`.env` 核心字段说明：

| 变量 | 说明 | 示例 |
|------|------|------|
| `API_KEY` | 上游 API 的 Key（必填，亦可写为 `DEEPSEEK_API_KEY`） | `sk-xxxxxxxx` |
| `BASE_URL` | 上游 API 的基础地址（亦可写为 `DEEPSEEK_BASE_URL`） | `https://api.deepseek.com/v1` |
| `DEFAULT_MODEL` | 默认模型（当 Codex 发送 OpenAI 原生模型名时，会自动替换为此值） | `deepseek-coder` |
| `REASONING_MODEL` | 推理模型（当 `reasoning.effort` 触发时自动切换的模型） | `deepseek-reasoner` |
| `PORT` | 代理监听端口 | `8080` |

### 2. 启动代理

```bash
# Docker 部署（推荐）
docker-compose up -d --build

# 或直接在本地用 Python 启动
pip install -r requirements.txt
python main.py
```

### 3. 配置 Codex

编辑 `%USERPROFILE%\.codex\config.toml` (Windows) 或 `~/.codex/config.toml` (Linux/macOS)。

在**原有配置基础上**，只需添加以下内容：

```toml
# 顶部添加：指定使用自定义 provider，并选择模型
model_provider = "openai-proxy"
model = "deepseek-coder"               # 改成你在 .env DEFAULT_MODEL 里配的模型名
model_reasoning_effort = "medium"

# 任意位置添加：定义自定义 provider
[model_providers.openai-proxy]
name = "openai-proxy"
base_url = "http://127.0.0.1:8080/v1"   # 代理地址，端口与 .env PORT 一致
experimental_bearer_token = "any-string" # 随意填，代理不校验此值
requires_openai_auth = true
```

**完整配置文件示例**（仅展示需要修改的部分，其余保持原样）：

```toml
model_provider = "openai-proxy"
model = "deepseek-coder"
model_reasoning_effort = "medium"

# ── 以下为 Codex 自动生成的内容，保持不动 ──────────────────────────────────────

[marketplaces.openai-bundled]
last_updated = "..."
source_type = "local"
source = '...'

[marketplaces.openai-primary-runtime]
last_updated = "..."
source_type = "local"
source = '...'

# ── 在文件末尾添加自定义 provider ────────────────────────────────────────────

[model_providers.openai-proxy]
name = "openai-proxy"
base_url = "http://127.0.0.1:8080/v1"
experimental_bearer_token = "any-string"
requires_openai_auth = true

# ── 以下插件配置保持不动 ──────────────────────────────────────────────────────

[plugins."documents@openai-primary-runtime"]
enabled = true

[plugins."spreadsheets@openai-primary-runtime"]
enabled = true

# ...其余内容不变
```

> **配置文件位置（Windows）**：`C:\Users\<你的用户名>\.codex\config.toml`

---

## 支持的上游提供商

只需修改 `.env` 即可一键切换上游，`config.toml` 无需任何改动：

| 提供商 | `BASE_URL` | `DEFAULT_MODEL` | `REASONING_MODEL` |
|--------|------------|-----------------|-------------------|
| **DeepSeek 官方** | `https://api.deepseek.com/v1` | `deepseek-coder` | `deepseek-reasoner` |
| **SiliconFlow** | `https://api.siliconflow.cn/v1` | `deepseek-ai/DeepSeek-V3` | `deepseek-ai/DeepSeek-R1` |
| **月之暗面 Kimi** | `https://api.moonshot.cn/v1` | `moonshot-v1-8k` | - |
| **智谱 GLM** | `https://open.bigmodel.cn/api/paas/v4` | `glm-4` | - |
| **阿里百炼 Qwen** | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-coder-plus` | - |
| **Groq** | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` | `deepseek-r1-distill-llama-70b` |

切换配置后，只需执行 `docker-compose restart` 即可。

### 使用 API 中转站

中转站（国内第三方转发服务）同样完全支持，配置方式相同：

```env
API_KEY=中转站给你的 Key
BASE_URL=https://api.your-relay.com/v1   # 中转站地址
DEFAULT_MODEL=claude-3-5-sonnet                    # 填中转站支持的任意模型名
REASONING_MODEL=claude-3-5-opus                    # 可选，reasoning 触发时使用
```

> **提示**：代理只会替换 `gpt-`、`o1`、`o3`、`codex-` 等 OpenAI 原生模型名前缀。像 `claude-`、`gemini-`、`qwen-` 等其他前缀在通过本代理时会**直接透传**给中游/上游，无需任何额外适配。

---

## 验证代理是否正常

```bash
curl http://127.0.0.1:8080/health
```

返回示例：
```json
{
  "status": "ok",
  "upstream_base_url": "https://api.deepseek.com/v1",
  "default_model": "deepseek-coder",
  "api_key_set": true
}
```

---

## 实时日志与端口修改

### 1. 修改监听端口

若想修改代理运行端口（如改至 `9000`）：
1. 修改 `.env` 文件中的 `PORT=9000`。
2. 修改 `docker-compose.yml` 中的端口映射 `9000:9000`（双向一致）。
3. 修改 Codex `config.toml` 中对应的地址为 `http://127.0.0.1:9000/v1`。
4. 重新构建启动：`docker-compose up -d --build`。

### 2. 实时日志查看

```bash
docker-compose logs -f
```

调试时可将 `.env` 里的 `LOG_LEVEL=DEBUG`，会打印完整的转译请求/响应内容。

---

## 工作原理

### 请求转译（Codex → 上游）

| Responses API 字段 | Chat Completions 字段 |
|---|---|
| `input`（字符串/列表）| `messages`（role/content 数组）|
| `instructions` | `messages[0]`（system role）|
| `tools`（函数定义）| `tools`（Chat 格式，自动转换）|
| `function_call_output` | `role: tool` 消息 |
| `max_output_tokens` | `max_tokens` |
| `reasoning.effort` | 自动切换到 `REASONING_MODEL` |

### 响应转译（上游 → Codex）

流式模式下按顺序发出 Responses API 规范的 SSE 事件：

```
response.created
response.output_item.added
response.content_part.added
response.reasoning_summary_part.added   ← 推理过程思维链（如有）
response.reasoning_summary_text.delta   ← 逐 token 推理过程
response.output_text.delta              ← 逐 token 正文输出
response.output_text.done
response.output_item.done
response.completed
```

---

## 文件结构

```
codex-openai-proxy/
├── main.py              # 核心转译中间件（FastAPI）
├── requirements.txt     # 依赖
├── Dockerfile
├── docker-compose.yml
├── .dockerignore
├── .env.example         # 配置模板
├── start.ps1            # Windows 一键启动脚本
├── start.sh             # Linux/WSL 一键启动脚本
└── README.md
```
