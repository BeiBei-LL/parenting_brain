from common.config.query_config import query_config
from common.logging.logger import logger, node_log, step_log
from processor.query_processor.state import QueryGraphState
from utils.task_utils import add_done_task, add_running_task


@step_log("web_search.validate_and_get_data")
def validate_and_get_data(state):
    rewritten_query = state.get("rewritten_query")
    if not rewritten_query:
        raise ValueError("rewritten_query 为空，无法执行联网搜索节点")
    return rewritten_query


@node_log("node_web_search_mcp")
def node_web_search_mcp(state: QueryGraphState) -> QueryGraphState:
    # TODO 1. 登记运行中任务
    session_id = state.get("session_id", "")
    is_stream = bool(state.get("is_stream"))
    add_running_task(session_id, "node_web_search_mcp", is_stream)

    # TODO 2. 校验重写问题
    validate_and_get_data(state)

    # TODO 3. 读取联网开关并按 MVP 约定记录日志
    if query_config.web_search_enabled:
        logger.warning("MCP 联网搜索在 MVP 未接入，返回空列表")
    else:
        logger.info("MCP 联网搜索已关闭（WEB_SEARCH_ENABLED=false），返回空列表")

    # TODO 4. 固定写入空结果
    state["web_search_docs"] = []

    # TODO 5. 记录节点完成信息
    logger.info(f"[{session_id}] 联网搜索节点完成（MVP 固定空结果）")

    # TODO 6. 登记已完成任务
    add_done_task(session_id, "node_web_search_mcp", is_stream)

    # TODO 7. 返回本路更新（并行分支只返回自己的字段）
    return {"web_search_docs": []}
