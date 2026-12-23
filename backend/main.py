"""医疗 AI 智能导诊与用药助手

启动：uvicorn backend.main:app --reload --port 8002

接口：
- POST /auth/login    登录签发 JWT（公开）
- GET  /auth/me       校验 token 并回显当前用户（需鉴权）
- POST /chat          SSE 流式问答（打字机效果，需鉴权）
- GET  /history/{sid} 会话历史（需鉴权）
- DELETE /history/{sid} 清空会话（需鉴权）
- GET  /sessions      会话列表（需鉴权）
- GET  /api/health    探活（neo4j / llm / cache，公开）
- GET  /              前端页面（公开，登录页由前端渲染）

实现说明：
- SSE 真流式：报告节点用 llm.stream() 逐句生成，按句过剂量护栏后
  经线程安全队列实时下发 token，不必等整条流水线跑完；
  各阶段单独发 stage 事件，前端可显示进度。
- 缓存命中时直接回放历史答案，跳过 Agent 流水线。
- 剂量护栏在每句下发前处理，避免剂量表达式被 token 边界切断。
"""
import asyncio
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI, HTTPException, Depends
from fastapi.responses import StreamingResponse, HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from backend.pipeline import run_pipeline_safe
from backend.cache import cache
from backend import history
from backend import auth
from config import settings

app = FastAPI(title="医疗 AI 智能导诊与用药助手", version="1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    question: str
    session_id: str = "default"
    use_cache: bool = True


class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/auth/login")
def login(req: LoginRequest):
    """登录：校验账号密码，签发 JWT。失败统一 401，不泄露账号是否存在。"""
    if req.username != settings.AUTH_USERNAME or not auth.verify_password(req.password):
        raise HTTPException(401, "用户名或密码错误")
    token, expires_in = auth.create_access_token(req.username)
    return {"access_token": token, "token_type": "bearer", "expires_in": expires_in}


@app.get("/auth/me")
def me(user: str = Depends(auth.current_user)):
    """前端启动时用 token 换取当前用户，token 失效则返回 401 触发重新登录。"""
    return {"username": user}


_BASE = os.path.dirname(os.path.abspath(__file__))
_STATIC = os.path.join(_BASE, "static", "index.html")
_DIST = os.path.join(os.path.dirname(_BASE), "frontend", "dist")


@app.get("/")
def index():
    """优先返回 Vue3 构建产物；未构建时回退到单文件页面。"""
    built = os.path.join(_DIST, "index.html")
    if os.path.exists(built):
        return FileResponse(built)
    if os.path.exists(_STATIC):
        return FileResponse(_STATIC)
    return HTMLResponse("<h1>医疗 AI 智能导诊与用药助手</h1><p>前端页面未找到</p>")


@app.get("/legacy")
def legacy_index():
    """保留升级前的单文件页面，便于对比与回退。"""
    if os.path.exists(_STATIC):
        return FileResponse(_STATIC)
    return HTMLResponse("<p>单文件页面已移除</p>")


if os.path.isdir(os.path.join(_DIST, "assets")):
    app.mount("/assets", StaticFiles(directory=os.path.join(_DIST, "assets")), name="assets")


@app.get("/api/engine")
def engine_info():
    from config import settings
    return {"configured": settings.AGENT_ENGINE, "langgraph_available": _langgraph_ok()}


def _langgraph_ok() -> bool:
    try:
        from backend.graph_flow import app as graph_app
        return graph_app is not None
    except Exception:
        return False


@app.get("/api/health")
def health():
    result = {"api": "ok", "cache": cache.backend_name, "engine": settings.AGENT_ENGINE}
    try:
        from neo4j_tools.connection import get_graph
        g = get_graph()
        g.run("RETURN 1 AS x").data()
        result["neo4j"] = "ok"
    except Exception as e:
        result["neo4j"] = f"error: {str(e)[:80]}"
    try:
        from agents.llm import get_llm
        get_llm()
        result["llm"] = "ok"
    except Exception as e:
        result["llm"] = f"error: {str(e)[:80]}"
    return result


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


_SENT_END = re.compile(r"[。！？；\n]")


def _split_sentences(text: str):
    """缓存回放时按句切分，避免一个 token 事件携带整篇报告。"""
    out, start = [], 0
    for m in _SENT_END.finditer(text):
        out.append(text[start:m.end()])
        start = m.end()
    if text[start:]:
        out.append(text[start:])
    return out


@app.post("/chat")
async def chat(req: ChatRequest, user: str = Depends(auth.current_user)):
    if not req.question.strip():
        raise HTTPException(400, "问题不能为空")

    async def stream():
        t0 = time.time()
        hit_cache = False
        payload = None
        engine_meta = {}
        t_first_token = None  # 真 TTFT：第一个 token 下发时间
        retrieval_detail = None

        # 1. 缓存命中：直接吐历史答案（前端 pump 会做打字机效果）
        if req.use_cache:
            cached = cache.get(req.question)
            if cached:
                hit_cache = True
                payload = cached
                yield _sse("stage", {"name": "cache", "msg": "命中缓存，秒级返回"})

        # 2. 未命中：流水线放线程执行，报告节点边生成边把句子投递到队列
        if payload is None:
            yield _sse("stage", {"name": "perception", "msg": "正在理解你的问题并检索图谱…"})
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue = asyncio.Queue()
            _END = object()
            box = {}

            def emit(sentence: str):
                # 工作线程 → 事件循环，必须 call_soon_threadsafe
                loop.call_soon_threadsafe(queue.put_nowait, ("token", sentence))

            def emit_stage(payload: dict):
                loop.call_soon_threadsafe(queue.put_nowait, ("stage", payload))

            def work():
                try:
                    box["result"] = run_pipeline_safe(
                        req.question, on_token=emit, on_stage=emit_stage)
                except Exception as e:
                    box["error"] = e
                finally:
                    loop.call_soon_threadsafe(queue.put_nowait, (_END, None))

            task = asyncio.create_task(asyncio.to_thread(work))

            # 队列里来一条就立刻下发一条，不等整条流水线结束
            while True:
                kind, data = await queue.get()
                if kind is _END:
                    break
                if kind == "stage":
                    yield _sse("stage", data)
                    continue
                if t_first_token is None:
                    t_first_token = time.time()
                yield _sse("token", {"text": data})
            await task

            if "error" in box:
                msg = str(box["error"]).replace("\n", " ")[:160]
                yield _sse("error", {"msg": "服务暂时不可用", "detail": msg})
                yield _sse("done", {
                    "session_id": req.session_id,
                    "cached": False,
                    "elapsed_s": round(time.time() - t0, 2),
                    "sources": [],
                    "intent": None,
                    "confidence": None,
                    "error": msg,
                })
                return

            result = box["result"]
            engine_meta = {
                "engine": result.get("engine", "pipeline"),
                "route": result.get("route"),
                "trace": result.get("trace"),
            }
            perception = result.get("perception", {})
            retrieval = result.get("retrieval", {})
            diag = result.get("diagnosis", {})
            report = result.get("report", "")

            # 检索发生在报告之前，若此时再补发 retrieval stage 会破坏事件时序；
            # detail 随 done 回传，前端进度只依赖 stage.msg。
            retrieved_hit = retrieval.get("hit")
            retrieval_detail = {
                "hit": retrieved_hit,
                "msg": f"检索 {'命中' if retrieved_hit else '未命中'} 图谱",
                "intent": perception.get("intent"),
                "mode": retrieval.get("mode"),
                "disease": (retrieval.get("disease") or {}).get("name"),
                "confidence": diag.get("confidence"),
            }

            payload = {
                "report": report,
                "perception": perception,
                "retrieval": retrieval,
                "diagnosis": diag,
                "timing": result.get("timing", {}),
                "degraded": result.get("degraded", False),
            }
            cache.set(req.question, payload)
        else:
            # 缓存回放：按句节流下发，模拟生成节奏。
            # 缓存命中时若几毫秒内把整篇报告全推给前端，打字机泵来不及
            # 逐字消费，done 一到达渲染分支切换就会「一口气」刷出全文。
            for s in _split_sentences(payload.get("report", "")):
                if t_first_token is None:
                    t_first_token = time.time()
                else:
                    await asyncio.sleep(settings.CACHE_REPLAY_DELAY)
                yield _sse("token", {"text": s})

        report = payload.get("report", "")

        # 3. 完成事件：带元数据和来源
        sources = []
        d = (payload.get("retrieval", {}).get("disease") or {})
        if d.get("name"):
            sources.append({"type": "知识图谱", "name": d["name"], "alias": d.get("alias1")})
        for ev in (payload.get("diagnosis", {}).get("evidence") or [])[:3]:
            sources.append({"type": "图谱依据", "text": str(ev)})

        final = {
            "session_id": req.session_id,
            "cached": hit_cache,
            "elapsed_s": round(time.time() - t0, 2),
            "ttft_s": round((t_first_token - t0), 2) if t_first_token else None,
            "sources": sources,
            "intent": payload.get("perception", {}).get("intent"),
            "confidence": payload.get("diagnosis", {}).get("confidence"),
            "timing": payload.get("timing", {}),
            "degraded": payload.get("degraded", False),
            "engine": engine_meta.get("engine", "pipeline"),
            "route": engine_meta.get("route"),
            "trace": engine_meta.get("trace"),
            "retrieval_detail": retrieval_detail,
        }
        yield _sse("done", final)

        history.append(req.session_id, req.question, report, {
            "cached": hit_cache,
            "sources": sources,
            "confidence": final.get("confidence"),
        })

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.get("/history/{session_id}")
def get_history(session_id: str, user: str = Depends(auth.current_user)):
    return {"session_id": session_id, "items": history.get_history(session_id)}


@app.delete("/history/{session_id}")
def delete_history(session_id: str, user: str = Depends(auth.current_user)):
    history.clear(session_id)
    return {"ok": True, "session_id": session_id}


@app.get("/sessions")
def list_sessions(user: str = Depends(auth.current_user)):
    return {"sessions": history.list_sessions()}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host="0.0.0.0", port=8002, reload=True)
