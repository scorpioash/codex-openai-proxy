"""
Codex → DeepSeek 协议转译中间件
支持：流式/非流式、工具调用（tool calling）双向转译
"""

import os, json, uuid, time, httpx, logging
from typing import AsyncIterator
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import StreamingResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware

# ── 配置 ─────────────────────────────────────────────────────────────────────
# 支持通用 API_KEY / BASE_URL，且保持对原有 DEEPSEEK_ 前缀的完美向后兼容
API_KEY           = os.getenv("API_KEY", os.getenv("DEEPSEEK_API_KEY", ""))
BASE_URL          = os.getenv("BASE_URL", os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"))
DEFAULT_MODEL     = os.getenv("DEFAULT_MODEL", "deepseek-coder")
# 当 Codex 请求带 reasoning.effort 时使用的模型（需支持 reasoning_content 字段）
REASONING_MODEL   = os.getenv("REASONING_MODEL", "deepseek-reasoner")
LOG_LEVEL         = os.getenv("LOG_LEVEL", "INFO")

logging.basicConfig(level=getattr(logging, LOG_LEVEL.upper(), logging.INFO),
                    format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("codex-proxy")

app = FastAPI(title="Codex → OpenAI API Proxy", version="1.2.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# ─────────────────────────────────────────────────────────────────────────────
# 工具函数
# ─────────────────────────────────────────────────────────────────────────────

def _uid(prefix="id"): return f"{prefix}_{uuid.uuid4().hex[:16]}"

def _extract_text(content) -> str:
    if isinstance(content, str): return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(item.get("text", item.get("content", "")))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(filter(None, parts))
    if isinstance(content, dict): return content.get("text", str(content))
    return str(content) if content else ""


# ─────────────────────────────────────────────────────────────────────────────
# 请求转译：Responses API → Chat Completions
# ─────────────────────────────────────────────────────────────────────────────

def responses_input_to_messages(input_data) -> list[dict]:
    """
    把 Responses API input 列表转成 Chat messages。
    处理：普通文本、function_call（模型发出）、function_call_output（工具结果）
    """
    messages: list[dict] = []
    if isinstance(input_data, str):
        return [{"role": "user", "content": input_data}]
    if isinstance(input_data, dict):
        input_data = [input_data]
    if not isinstance(input_data, list):
        return messages

    # 先把 function_call 项收集起来，合并到同一条 assistant 消息
    pending_tool_calls: list[dict] = []

    def flush_tool_calls():
        if pending_tool_calls:
            messages.append({"role": "assistant", "content": None, "tool_calls": list(pending_tool_calls)})
            pending_tool_calls.clear()

    for item in input_data:
        if isinstance(item, str):
            flush_tool_calls()
            messages.append({"role": "user", "content": item})
            continue
        if not isinstance(item, dict):
            continue

        itype = item.get("type", "")
        role  = item.get("role", "")

        # ── 工具调用结果（Codex 把工具执行结果传回来）
        if itype == "function_call_output":
            flush_tool_calls()
            messages.append({
                "role": "tool",
                "tool_call_id": item.get("call_id", _uid("call")),
                "content": str(item.get("output", "")),
            })

        # ── 模型发出的工具调用（历史记录里可能有）
        elif itype == "function_call":
            pending_tool_calls.append({
                "id":   item.get("call_id", _uid("call")),
                "type": "function",
                "function": {
                    "name":      item.get("name", ""),
                    "arguments": item.get("arguments", "{}"),
                },
            })

        # ── 普通消息
        elif role == "system":
            flush_tool_calls()
            messages.append({"role": "system", "content": _extract_text(item.get("content", ""))})
        elif role in ("assistant", "model"):
            flush_tool_calls()
            messages.append({"role": "assistant", "content": _extract_text(item.get("content", ""))})
        else:
            flush_tool_calls()
            messages.append({"role": "user", "content": _extract_text(item.get("content", item.get("text", "")))})

    flush_tool_calls()
    return messages


def responses_tools_to_chat(tools) -> list[dict]:
    """
    Responses API tools 格式 → Chat Completions tools 格式
    Responses: {"type":"function","name":"x","description":"...","parameters":{}}
    Chat:      {"type":"function","function":{"name":"x","description":"...","parameters":{}}}
    """
    if not tools:
        return []
    result = []
    for t in tools:
        if t.get("type") == "function":
            result.append({
                "type": "function",
                "function": {
                    "name":        t.get("name", ""),
                    "description": t.get("description", ""),
                    "parameters":  t.get("parameters", {}),
                },
            })
        # computer_use / web_search 等内置工具 DeepSeek 不支持，跳过
    return result


# Codex 发来的 OpenAI 原生模型名前缀，命中则用 DEFAULT_MODEL 替换
_OPENAI_NATIVE_PREFIXES = (
    "gpt-", "o1", "o3", "o4", "codex-", "text-", "dall-e", "tts-", "whisper-",
)

def build_chat_payload(body: dict) -> dict:
    model = body.get("model", DEFAULT_MODEL)
    # 如果是 OpenAI 原生模型名（Codex 默认发的），替换成配置的 DEFAULT_MODEL
    # 如果是其他提供商的模型名（如 Qwen/xxx、glm-4），直接透传
    if any(model.startswith(p) for p in _OPENAI_NATIVE_PREFIXES):
        log.info("模型 %s 是 OpenAI 原生名称 → 替换为 %s", model, DEFAULT_MODEL)
        model = DEFAULT_MODEL

    # ── Reasoning 支持 ──────────────────────────────────────────────────────
    # Codex 发来 reasoning: {effort: "low"|"medium"|"high"} 时，
    # 切换到 REASONING_MODEL（需支持 reasoning_content 流式字段）。
    # 通过 .env 的 REASONING_MODEL 配置，默认 deepseek-reasoner。
    reasoning = body.get("reasoning") or {}
    effort = reasoning.get("effort", "") if isinstance(reasoning, dict) else ""
    if effort and model != REASONING_MODEL:
        model = REASONING_MODEL
        log.info("reasoning.effort=%s → 切换模型为 %s", effort, REASONING_MODEL)
    # ────────────────────────────────────────────────────────────────────────

    messages = []
    if instructions := (body.get("instructions") or body.get("system")):
        messages.append({"role": "system", "content": instructions})

    raw_input = body.get("input", body.get("messages", []))
    messages.extend(responses_input_to_messages(raw_input))

    payload: dict = {
        "model":    model,
        "messages": messages,
        "stream":   body.get("stream", False),
    }

    for k in ("temperature", "top_p", "max_tokens", "stop", "frequency_penalty", "presence_penalty"):
        if k in body: payload[k] = body[k]
    if "max_output_tokens" in body and "max_tokens" not in payload:
        payload["max_tokens"] = body["max_output_tokens"]

    # 工具调用
    chat_tools = responses_tools_to_chat(body.get("tools"))
    if chat_tools:
        payload["tools"] = chat_tools
        tc = body.get("tool_choice")
        if tc: payload["tool_choice"] = tc

    log.debug("Chat payload: %s", json.dumps(payload, ensure_ascii=False)[:800])
    return payload


# ─────────────────────────────────────────────────────────────────────────────
# 响应转译：Chat Completions → Responses API
# ─────────────────────────────────────────────────────────────────────────────

def chat_tool_calls_to_responses(tool_calls: list) -> list[dict]:
    """把 Chat Completions tool_calls 转成 Responses API output items"""
    items = []
    for tc in tool_calls:
        fn = tc.get("function", {})
        items.append({
            "id":        _uid("msg"),
            "object":    "response.output_item",
            "type":      "function_call",
            "call_id":   tc.get("id", _uid("call")),
            "name":      fn.get("name", ""),
            "arguments": fn.get("arguments", "{}"),
            "status":    "completed",
        })
    return items


def chat_response_to_responses(chat_resp: dict, response_id: str) -> dict:
    choice  = chat_resp.get("choices", [{}])[0]
    message = choice.get("message", {})
    text    = message.get("content") or ""
    finish  = choice.get("finish_reason", "stop")
    usage   = chat_resp.get("usage", {})

    output = []

    # 工具调用优先
    if message.get("tool_calls"):
        output.extend(chat_tool_calls_to_responses(message["tool_calls"]))
    elif text:
        output.append({
            "id":      _uid("msg"),
            "object":  "response.output_item",
            "type":    "message",
            "role":    "assistant",
            "status":  "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}],
        })

    return {
        "id":         response_id,
        "object":     "response",
        "created_at": int(time.time()),
        "model":      chat_resp.get("model", DEFAULT_MODEL),
        "status":     "completed",
        "output":     output,
        "usage": {
            "input_tokens":  usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
            "total_tokens":  usage.get("total_tokens", 0),
        },
        "stop_reason": finish,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 流式转译：Chat SSE → Responses SSE
# ─────────────────────────────────────────────────────────────────────────────

async def stream_chat_to_responses(upstream: httpx.Response, response_id: str, model: str) -> AsyncIterator[str]:
    def sse(event_type: str, data: dict) -> str:
        # Codex uses eventsource_stream which REQUIRES the `event:` line.
        # Format: "event: <type>\ndata: <json>\n\n"
        # The `type` field inside data must also match the event name.
        return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    item_id    = _uid("msg")
    created_at = int(time.time())

    yield sse("response.created", {"type": "response.created", "response": {
        "id": response_id, "object": "response", "created_at": created_at,
        "model": model, "status": "in_progress", "output": [],
    }})

    full_text      = ""
    finish_reason  = "stop"
    usage          = {}

    # 工具调用累积（流式 tool_calls 是分片到来的）
    tool_calls_buf: dict[int, dict] = {}   # index → {id, name, arguments}
    in_tool_call      = False
    text_started      = False
    reasoning_started = False   # DeepSeek-R1 reasoning_content 是否已开始

    async for line in upstream.aiter_lines():
        if not line.startswith("data:"): continue
        raw = line[5:].strip()
        if raw == "[DONE]": break
        try:
            chunk = json.loads(raw)
        except json.JSONDecodeError:
            continue

        if chunk.get("usage"):
            usage = chunk["usage"]

        choice = (chunk.get("choices") or [{}])[0]
        delta  = choice.get("delta", {})
        finish_reason = choice.get("finish_reason") or finish_reason

        # ── DeepSeek-R1 推理内容 delta（reasoning_content 字段）
        # 对应 Codex 的 response.reasoning_summary_text.delta 事件
        reasoning_token = delta.get("reasoning_content") or ""
        if reasoning_token:
            if not reasoning_started:
                reasoning_started = True
                # 告知 Codex 推理摘要块开始（summary_index=0）
                yield sse("response.reasoning_summary_part.added", {
                    "type": "response.reasoning_summary_part.added",
                    "item_id": item_id, "output_index": 0, "summary_index": 0,
                    "part": {"type": "summary_text", "text": ""},
                })
            yield sse("response.reasoning_summary_text.delta", {
                "type": "response.reasoning_summary_text.delta",
                "item_id": item_id, "output_index": 0, "summary_index": 0,
                "delta": reasoning_token,
            })

        # ── 工具调用 delta
        if delta.get("tool_calls"):
            in_tool_call = True
            for tc_delta in delta["tool_calls"]:
                idx = tc_delta.get("index", 0)
                if idx not in tool_calls_buf:
                    tool_calls_buf[idx] = {"id": "", "name": "", "arguments": ""}
                buf = tool_calls_buf[idx]
                if tc_delta.get("id"):          buf["id"]        += tc_delta["id"]
                fn = tc_delta.get("function", {})
                if fn.get("name"):              buf["name"]      += fn["name"]
                if fn.get("arguments"):         buf["arguments"] += fn["arguments"]

        # ── 文本 delta
        token = delta.get("content") or ""
        if token:
            if not text_started:
                text_started = True
                yield sse("response.output_item.added", {"type": "response.output_item.added", "output_index": 0, "item": {
                    "id": item_id, "object": "response.output_item", "type": "message",
                    "role": "assistant", "status": "in_progress", "content": [],
                }})
                yield sse("response.content_part.added", {"type": "response.content_part.added",
                    "item_id": item_id, "output_index": 0, "content_index": 0,
                    "part": {"type": "output_text", "text": "", "annotations": []},
                })
            full_text += token
            yield sse("response.output_text.delta", {"type": "response.output_text.delta",
                "item_id": item_id, "output_index": 0, "content_index": 0, "delta": token,
            })

    # ── 流结束：发出完成事件
    if in_tool_call and tool_calls_buf:
        # 工具调用完成事件
        for idx in sorted(tool_calls_buf):
            buf     = tool_calls_buf[idx]
            tc_id   = buf["id"] or _uid("call")
            fc_item = {
                "id": _uid("msg"), "object": "response.output_item",
                "type": "function_call", "call_id": tc_id,
                "name": buf["name"], "arguments": buf["arguments"], "status": "completed",
            }
            yield sse("response.output_item.added",  {"type": "response.output_item.added",  "output_index": idx, "item": fc_item})
            yield sse("response.output_item.done",   {"type": "response.output_item.done",   "output_index": idx, "item": fc_item})

        yield sse("response.completed", {"type": "response.completed", "response": {
            "id": response_id, "object": "response", "created_at": created_at,
            "model": model, "status": "completed",
            "output": [{"id": _uid("msg"), "object": "response.output_item", "type": "function_call",
                        "call_id": v["id"] or _uid("call"), "name": v["name"],
                        "arguments": v["arguments"], "status": "completed"}
                       for v in tool_calls_buf.values()],
            "usage": {"input_tokens": usage.get("prompt_tokens", 0),
                      "output_tokens": usage.get("completion_tokens", 0),
                      "total_tokens": usage.get("total_tokens", 0)},
            "stop_reason": finish_reason,
        }})
    else:
        # 普通文本完成事件
        if text_started:
            yield sse("response.output_text.done", {"type": "response.output_text.done",
                "item_id": item_id, "output_index": 0, "content_index": 0, "text": full_text,
            })
            yield sse("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": {
                "id": item_id, "object": "response.output_item", "type": "message",
                "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": full_text, "annotations": []}],
            }})

        yield sse("response.completed", {"type": "response.completed", "response": {
            "id": response_id, "object": "response", "created_at": created_at,
            "model": model, "status": "completed",
            "output": [{"id": item_id, "object": "response.output_item", "type": "message",
                        "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": full_text, "annotations": []}]}],
            "usage": {"input_tokens": usage.get("prompt_tokens", 0),
                      "output_tokens": usage.get("completion_tokens", 0),
                      "total_tokens": usage.get("total_tokens", 0)},
            "stop_reason": finish_reason,
        }})


# ─────────────────────────────────────────────────────────────────────────────
# 路由
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/v1/responses")
async def handle_responses(request: Request):
    if not API_KEY:
        raise HTTPException(500, "未设置 API_KEY 或 DEEPSEEK_API_KEY")
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "请求体不是合法的 JSON")

    log.info("收到请求 model=%s stream=%s tools=%s",
             body.get("model"), body.get("stream"), bool(body.get("tools")))

    chat_payload = build_chat_payload(body)
    response_id  = _uid("resp")
    is_stream    = chat_payload.get("stream", False)
    auth_headers = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}
    url          = f"{BASE_URL.rstrip('/')}/chat/completions"

    if is_stream:
        # ── 关键修复：把 httpx client 和 stream 的生命周期放进生成器内部 ──
        # 如果在外层 async with 里 return StreamingResponse，
        # async with 会在函数返回时立刻关闭上游连接，导致 body decode error。
        async def event_generator():
            async with httpx.AsyncClient(timeout=120.0) as client:
                async with client.stream("POST", url, json=chat_payload, headers=auth_headers) as upstream:
                    if upstream.status_code != 200:
                        err = await upstream.aread()
                        log.error("上游错误 %d: %s", upstream.status_code, err[:300])
                        # 发一个 error 事件让 Codex 感知到，而不是直接断流
                        yield (
                            f"event: error\n"
                            f"data: {json.dumps({'type':'error','code':upstream.status_code,'message':err.decode()})}\n\n"
                        )
                        return
                    async for chunk in stream_chat_to_responses(upstream, response_id, chat_payload["model"]):
                        yield chunk

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    else:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(url, json=chat_payload, headers=auth_headers)
            if resp.status_code != 200:
                raise HTTPException(resp.status_code, resp.text)
            return JSONResponse(chat_response_to_responses(resp.json(), response_id))


@app.api_route("/v1/{path:path}", methods=["GET", "POST", "DELETE", "PUT"])
async def passthrough(path: str, request: Request):
    if not API_KEY:
        raise HTTPException(500, "未设置 API_KEY 或 DEEPSEEK_API_KEY")
    url     = f"{BASE_URL.rstrip('/')}/{path}"
    headers = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}
    body    = await request.body()
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.request(request.method, url, content=body, headers=headers,
                                    params=dict(request.query_params))
    return JSONResponse(resp.json(), status_code=resp.status_code)


@app.get("/health")
async def health():
    return {"status": "ok", "upstream_base_url": BASE_URL,
            "default_model": DEFAULT_MODEL, "api_key_set": bool(API_KEY)}


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8080))
    log.info("启动代理 http://0.0.0.0:%d", port)
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)

