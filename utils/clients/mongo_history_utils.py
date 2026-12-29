from datetime import datetime
from threading import Lock
from typing import Any, Dict, List

from bson import ObjectId
from pymongo import DESCENDING, MongoClient

from common.config.mongo_config import mongo_config
from common.logging.logger import logger

HISTORY_COLLECTION = "chat_history"
_FILTER_KEYS = ("age_group", "problem_type", "content_type")


def _default_filters() -> Dict[str, Any]:
    return {key: None for key in _FILTER_KEYS}


def _normalize_filters(filters) -> Dict[str, Any]:
    normalized = _default_filters()
    if isinstance(filters, dict):
        for key in _FILTER_KEYS:
            if key in filters:
                normalized[key] = filters.get(key)
    return normalized


class HistoryMongoTool:
    def __init__(self):
        if not mongo_config.mongo_url:
            raise ValueError("缺少 MONGO_URL 配置，无法连接 MongoDB")
        try:
            self.client = MongoClient(
                mongo_config.mongo_url, serverSelectionTimeoutMS=3000
            )
            self.db = self.client[mongo_config.db_name]
            self.chat_history = self.db[HISTORY_COLLECTION]
            self.chat_history.create_index([("session_id", 1), ("ts", -1)])
            logger.info(
                f"MongoDB 历史库连接成功：db={mongo_config.db_name}，"
                f"collection={HISTORY_COLLECTION}"
            )
        except Exception as exc:
            logger.opt(exception=True).error(f"MongoDB 历史库连接失败：{exc}")
            raise


_history_mongo_tool = None
_tool_lock = Lock()


def get_history_mongo_tool() -> HistoryMongoTool:
    global _history_mongo_tool
    if _history_mongo_tool is not None:
        return _history_mongo_tool
    with _tool_lock:
        if _history_mongo_tool is None:
            _history_mongo_tool = HistoryMongoTool()
    return _history_mongo_tool


def save_chat_message(
    session_id: str,
    role: str,
    text: str,
    rewritten_query: str = "",
    intent: str = "",
    filters: Dict[str, Any] | None = None,
    sources: List[Dict[str, Any]] | None = None,
    image_urls: List[str] | None = None,
    message_id: str | None = None,
) -> str:
    ts = datetime.now().timestamp()
    document = {
        "session_id": session_id,
        "role": role,
        "text": text or "",
        "rewritten_query": rewritten_query or "",
        "intent": intent or "",
        "filters": _normalize_filters(filters),
        "sources": list(sources) if sources is not None else [],
        "image_urls": list(image_urls) if image_urls is not None else [],
        "ts": ts,
    }

    mongo_tool = get_history_mongo_tool()
    if message_id:
        mongo_tool.chat_history.update_one(
            {"_id": ObjectId(message_id)}, {"$set": document}
        )
        return message_id

    result = mongo_tool.chat_history.insert_one(document)
    return str(result.inserted_id)


def get_recent_messages(session_id: str, limit: int = 10) -> List[Dict[str, Any]]:
    if limit <= 0:
        return []
    try:
        mongo_tool = get_history_mongo_tool()
        cursor = (
            mongo_tool.chat_history.find({"session_id": session_id})
            .sort("ts", DESCENDING)
            .limit(limit)
        )
        messages = list(cursor)
        messages.reverse()
        return messages
    except Exception as exc:
        logger.opt(exception=True).error(
            f"读取会话历史失败：session_id={session_id}，error={exc}"
        )
        return []


def clear_history(session_id: str) -> int:
    try:
        mongo_tool = get_history_mongo_tool()
        result = mongo_tool.chat_history.delete_many({"session_id": session_id})
        logger.info(
            f"清空会话历史完成：session_id={session_id}，deleted={result.deleted_count}"
        )
        return result.deleted_count
    except Exception as exc:
        logger.opt(exception=True).error(
            f"清空会话历史失败：session_id={session_id}，error={exc}"
        )
        return 0


def update_message_sources(ids: List[str], sources: List[Dict[str, Any]]) -> int:
    if not ids:
        return 0
    try:
        mongo_tool = get_history_mongo_tool()
        object_ids = [ObjectId(item) for item in ids]
        result = mongo_tool.chat_history.update_many(
            {"_id": {"$in": object_ids}},
            {"$set": {"sources": list(sources) if sources is not None else []}},
        )
        return result.modified_count
    except Exception as exc:
        logger.opt(exception=True).error(f"更新历史 sources 失败：{exc}")
        return 0
