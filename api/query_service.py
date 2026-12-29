import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uuid

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
import uvicorn

from common.constants.content_constants import (
    DEFAULT_PAGE_SIZE,
    DOC_KEYWORD_FIELDS,
    MAX_PAGE_SIZE,
)
from common.constants.enums import (
    AGE_GROUPS,
    CONTENT_TYPES,
    PROBLEM_TYPES,
    expand_filter_value,
)
from common.constants.query_constants import HISTORY_API_LIMIT
from common.logging.logger import logger
from processor.query_processor.main_graph import query_app
from processor.query_processor.state import create_query_default_state
from utils.clients.milvus_utils import (
    get_doc_metadata,
    list_doc_chunks,
    list_doc_metadata,
)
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


def _clean_optional(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _string_value(doc: dict, field: str) -> str:
    value = doc.get(field) if isinstance(doc, dict) else None
    return str(value) if value is not None else ""


def _int_value(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_bounded_int(raw, default: int, low: int, high: int | None = None) -> int:
    if raw is None:
        return default
    text = str(raw).strip()
    if not text:
        return default
    try:
        value = int(text)
    except (TypeError, ValueError):
        return default
    if value < low:
        return low
    if high is not None and value > high:
        return high
    return value


def filter_docs(
    docs,
    age_group=None,
    problem_type=None,
    content_type=None,
    keyword=None,
):
    ag = _clean_optional(age_group)
    pt = _clean_optional(problem_type)
    ct = _clean_optional(content_type)
    kw = _clean_optional(keyword)

    if ag is not None and ag not in AGE_GROUPS:
        return []
    if pt is not None and pt not in PROBLEM_TYPES:
        return []
    if ct is not None and ct not in CONTENT_TYPES:
        return []

    ag_allowed = expand_filter_value(ag) if ag is not None else None
    pt_allowed = expand_filter_value(pt) if pt is not None else None
    kw_lower = kw.lower() if kw is not None else None

    result = []
    for doc in docs or []:
        if not isinstance(doc, dict):
            continue
        if ag_allowed is not None and str(doc.get("age_group") or "") not in ag_allowed:
            continue
        if (
            pt_allowed is not None
            and str(doc.get("problem_type") or "") not in pt_allowed
        ):
            continue
        if ct is not None and str(doc.get("content_type") or "") != ct:
            continue
        if kw_lower is not None:
            if not any(
                kw_lower in str(doc.get(field) or "").lower()
                for field in DOC_KEYWORD_FIELDS
            ):
                continue
        result.append(doc)
    return result


def sort_docs(docs) -> list[dict]:
    return sorted(
        list(docs or []),
        key=lambda doc: str(doc.get("doc_id") or "") if isinstance(doc, dict) else "",
    )


def paginate_items(items, page: int, page_size: int) -> tuple[list[dict], int]:
    items = list(items or [])
    total = len(items)
    if page < 1 or page_size < 1:
        return [], total
    start = (page - 1) * page_size
    return items[start:start + page_size], total


def build_doc_summary(doc: dict) -> dict:
    doc = doc if isinstance(doc, dict) else {}
    return {
        "doc_id": _string_value(doc, "doc_id"),
        "article_title": _string_value(doc, "article_title"),
        "author": _string_value(doc, "author"),
        "content_type": _string_value(doc, "content_type"),
        "age_group": _string_value(doc, "age_group"),
        "problem_type": _string_value(doc, "problem_type"),
        "scenario": _string_value(doc, "scenario"),
        "source_file": _string_value(doc, "source_file"),
        "source_path": _string_value(doc, "source_path"),
        "chunk_count": _int_value(doc.get("chunk_count")),
    }


def build_doc_detail(doc: dict) -> dict:
    doc = doc if isinstance(doc, dict) else {}
    return {
        "doc_id": _string_value(doc, "doc_id"),
        "article_title": _string_value(doc, "article_title"),
        "author": _string_value(doc, "author"),
        "content_type": _string_value(doc, "content_type"),
        "age_group": _string_value(doc, "age_group"),
        "problem_type": _string_value(doc, "problem_type"),
        "scenario": _string_value(doc, "scenario"),
        "source_file": _string_value(doc, "source_file"),
        "source_path": _string_value(doc, "source_path"),
        "source_url": _string_value(doc, "source_url"),
        "chunk_count": _int_value(doc.get("chunk_count")),
    }


def build_chunk_items(chunks) -> list[dict]:
    items = []
    for chunk in chunks or []:
        if not isinstance(chunk, dict):
            continue
        items.append(
            {
                "chunk_id": _string_value(chunk, "chunk_id"),
                "title": _string_value(chunk, "title"),
                "parent_title": _string_value(chunk, "parent_title"),
                "part": _int_value(chunk.get("part")),
                "content": _string_value(chunk, "content"),
            }
        )
    items.sort(key=lambda item: (item["part"], item["chunk_id"]))
    return items


@app.get("/content.html")
def content_html():
    html_path = PROJECT_ROOT / "page" / "content.html"
    if not html_path.is_file():
        return JSONResponse(status_code=500, content={"error": "content.html 不存在"})
    return FileResponse(path=str(html_path), media_type="text/html")


@app.get("/contents")
def content_list(
    page: str | None = None,
    page_size: str | None = None,
    age_group: str | None = None,
    problem_type: str | None = None,
    content_type: str | None = None,
    keyword: str | None = None,
):
    page_val = parse_bounded_int(page, 1, 1, None)
    size_val = parse_bounded_int(page_size, DEFAULT_PAGE_SIZE, 1, MAX_PAGE_SIZE)
    try:
        docs = list_doc_metadata()
        filtered = filter_docs(
            docs,
            age_group=age_group,
            problem_type=problem_type,
            content_type=content_type,
            keyword=keyword,
        )
        ordered = sort_docs(filtered)
        page_docs, total = paginate_items(ordered, page_val, size_val)
        items = [build_doc_summary(doc) for doc in page_docs]
        return {
            "total": total,
            "page": page_val,
            "page_size": size_val,
            "items": items,
        }
    except Exception as exc:
        logger.opt(exception=True).error(f"查询内容列表失败：{exc}")
        return JSONResponse(status_code=500, content={"error": "查询文档列表失败"})


@app.get("/contents/{doc_id}")
def content_detail(doc_id: str):
    try:
        row = get_doc_metadata(doc_id)
        if not row:
            return JSONResponse(status_code=404, content={"error": "文档不存在"})
        lookup_id = str(row.get("doc_id") or doc_id)
        raw_chunks = list_doc_chunks(lookup_id)
    except Exception as exc:
        logger.opt(exception=True).error(f"查询内容详情失败：{exc}")
        return JSONResponse(status_code=500, content={"error": "查询文档详情失败"})
    return {
        "doc": build_doc_detail(row),
        "chunks": build_chunk_items(raw_chunks),
    }


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8001)
