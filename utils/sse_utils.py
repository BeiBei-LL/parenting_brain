import asyncio
import json
import queue
from threading import Lock
from typing import Any, AsyncGenerator, Dict, Optional

from fastapi import Request

from common.logging.logger import logger


class SSEEvent:
    READY = "ready"
    PROGRESS = "progress"
    DELTA = "delta"
    FINAL = "final"
    ERROR = "error"
    CLOSE = "__close__"


_session_stream: Dict[str, queue.Queue] = {}
_stream_lock = Lock()


def get_sse_queue(session_id: str) -> Optional[queue.Queue]:
    with _stream_lock:
        return _session_stream.get(session_id)


def create_sse_queue(session_id: str) -> queue.Queue:
    q: queue.Queue = queue.Queue()
    with _stream_lock:
        _session_stream[session_id] = q
    logger.debug(f"[SSE] 创建队列：session_id={session_id}")
    return q


def remove_sse_queue(session_id: str) -> None:
    with _stream_lock:
        _session_stream.pop(session_id, None)
    logger.debug(f"[SSE] 移除队列：session_id={session_id}")


def _sse_pack(event: str, data: Dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


def push_to_session(session_id: str, event: str, data: Dict[str, Any]) -> None:
    stream_queue = get_sse_queue(session_id)
    if stream_queue is None:
        logger.debug(f"[SSE] 无队列可推送：session_id={session_id}，event={event}")
        return
    stream_queue.put({"event": event, "data": data})


async def sse_generator(
    session_id: str, request: Request
) -> AsyncGenerator[str, None]:
    stream_queue = get_sse_queue(session_id)
    if stream_queue is None:
        logger.debug(f"[SSE] 生成器未找到队列：session_id={session_id}")
        return

    loop = asyncio.get_running_loop()
    try:
        yield _sse_pack(SSEEvent.READY, {})
        while True:
            if await request.is_disconnected():
                logger.debug(f"[SSE] 客户端已断开：session_id={session_id}")
                break

            try:
                msg = await loop.run_in_executor(
                    None, stream_queue.get, True, 1.0
                )
            except queue.Empty:
                continue

            event = msg.get("event")
            data = msg.get("data")
            if event == SSEEvent.CLOSE:
                break
            yield _sse_pack(event, data)
    except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
        logger.debug(f"[SSE] 连接关闭：session_id={session_id}")
        return
    except Exception as exc:
        logger.opt(exception=True).error(
            f"[SSE] 生成器异常：session_id={session_id}，error={exc}"
        )
    finally:
        remove_sse_queue(session_id)
