import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uuid

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
import uvicorn

from common.constants.query_constants import HISTORY_API_LIMIT
from common.logging.logger import logger
from processor.query_processor.main_graph import query_app
from processor.query_processor.state import create_query_default_state
from utils.clients.mongo_history_utils import clear_history, get_recent_messages
from utils.path_util import PROJECT_ROOT
from utils.sse_utils import (
    SSEEvent,
    create_sse_queue,
    get_sse_queue,
    push_to_session,
    sse_generator,
)
from utils.task_utils import (
    TASK_STATUS_COMPLETED,
    TASK_STATUS_FAILED,
    TASK_STATUS_PROCESSING,
    clear_task,
    update_task_status,
)

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, description="用户问题")
    session_id: str | None = Field(None, description="会话ID，不传则新建")
    is_stream: bool = Field(True, description="是否SSE流式")


class QueryResponse(BaseModel):
    session_id: str = Field(..., description="会话ID")
    answer: str = Field("", description="答案")
    intent: str = Field("", description="意图")
    sources: list[dict] = Field(default_factory=list, description="来源")
    image_urls: list[str] = Field(default_factory=list, description="图片链接")
    status: str = Field("completed", description="状态")


def run_query_graph(session_id: str, user_query: str, is_stream: bool):
    try:
        clear_task(session_id)
        update_task_status(session_id, TASK_STATUS_PROCESSING, is_stream)
        logger.info(
            f"[{session_id}] 开始执行检索图，is_stream={is_stream}，"
            f"query_len={len(user_query)}"
        )
        init_state = create_query_default_state(
            session_id=session_id,
            is_stream=is_stream,
            original_query=user_query,
        )
        final_state = query_app.invoke(init_state)
        update_task_status(session_id, TASK_STATUS_COMPLETED, is_stream)
        logger.info(f"[{session_id}] 检索图执行完成")

        if is_stream:
            push_to_session(
                session_id,
                SSEEvent.FINAL,
                {
                    "answer": final_state.get("answer", ""),
                    "status": "completed",
                    "intent": final_state.get("intent", ""),
                    "sources": final_state.get("sources", []),
                    "image_urls": final_state.get("image_urls", []),
                },
            )
        return final_state
    except Exception as exc:
        update_task_status(session_id, TASK_STATUS_FAILED, is_stream)
        logger.opt(exception=True).error(
            f"[{session_id}] 检索图执行失败：{exc}"
        )
        if is_stream:
            push_to_session(session_id, SSEEvent.ERROR, {"error": str(exc)})
            return None
        raise


@app.get("/chat.html")
def chat_html():
    html_path = PROJECT_ROOT / "page" / "chat.html"
    if not html_path.is_file():
        return JSONResponse(status_code=500, content={"error": "chat.html 不存在"})
    return FileResponse(path=str(html_path), media_type="text/html")


@app.get("/health")
def health_check():
    return {"status": "ok"}


@app.post("/query")
def query(query_request: QueryRequest, background_tasks: BackgroundTasks):
    user_query = query_request.query.strip()
    if not user_query:
        return JSONResponse(status_code=400, content={"error": "query 不能为空"})

    session_id = query_request.session_id or str(uuid.uuid4())
    is_stream = query_request.is_stream
    logger.info(
        f"[{session_id}] 收到查询请求，is_stream={is_stream}，"
        f"query_len={len(user_query)}"
    )

    if is_stream:
        create_sse_queue(session_id)
        background_tasks.add_task(
            run_query_graph,
            session_id=session_id,
            user_query=user_query,
            is_stream=True,
        )
        return {"session_id": session_id, "status": "processing"}

    try:
        final_state = run_query_graph(
            session_id=session_id, user_query=user_query, is_stream=False
        )
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})

    response = QueryResponse(
        session_id=session_id,
        answer=final_state.get("answer", "") if final_state else "",
        intent=final_state.get("intent", "") if final_state else "",
        sources=final_state.get("sources", []) if final_state else [],
        image_urls=final_state.get("image_urls", []) if final_state else [],
        status="completed",
    )
    return response.model_dump()


@app.get("/stream/{session_id}")
def stream(session_id: str, request: Request):
    if get_sse_queue(session_id) is None:
        return JSONResponse(
            status_code=404, content={"error": "会话不存在或已结束"}
        )
    return StreamingResponse(
        sse_generator(session_id, request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/history/{session_id}")
def get_history(session_id: str):
    records = get_recent_messages(session_id, limit=HISTORY_API_LIMIT)
    messages = []
    for record in records:
        messages.append(
            {
                "role": record.get("role", ""),
                "text": record.get("text", ""),
                "intent": record.get("intent", "") or "",
                "sources": record.get("sources", []) or [],
                "image_urls": record.get("image_urls", []) or [],
                "ts": float(record.get("ts") or 0.0),
            }
        )
    return {"session_id": session_id, "messages": messages}


@app.delete("/history/{session_id}")
def delete_history(session_id: str):
    deleted_count = clear_history(session_id)
    return {"session_id": session_id, "deleted_count": deleted_count}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8001)
