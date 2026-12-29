from langchain_core.messages import HumanMessage
from langchain_core.output_parsers import JsonOutputParser

from common.constants.enums import AGE_GROUPS, CONTENT_TYPES, PROBLEM_TYPES
from common.constants.query_constants import HISTORY_LIMIT, INTENTS, RISK_TYPES
from common.logging.logger import logger, node_log, step_log
from processor.query_processor.state import QueryGraphState
from utils.clients.mongo_history_utils import get_recent_messages, save_chat_message
from utils.lm.lm_utils import get_llm_client
from utils.load_prompt import load_prompt
from utils.task_utils import add_done_task, add_running_task


def _empty_filters() -> dict:
    return {"age_group": None, "problem_type": None, "content_type": None}


@step_log("query_confirm.validate_and_get_data")
def validate_and_get_data(state):
    session_id = state.get("session_id")
    original_query = state.get("original_query")
    if not session_id or not original_query:
        logger.error("session_id 或 original_query 为空，无法继续")
        raise ValueError("session_id 或 original_query 为空，无法继续")
    return session_id, original_query


@step_log("query_confirm.get_history_by_session_id")
def get_history_by_session_id(session_id):
    return get_recent_messages(session_id, limit=HISTORY_LIMIT)


@step_log("query_confirm.format_history_text")
def format_history_text(records):
    if not records:
        return "没有历史对话记录"
    lines = []
    for index, record in enumerate(records, start=1):
        role = record.get("role")
        text = record.get("text") or ""
        if role == "user":
            lines.append(f"编号:{index},用户提问:{text}")
        else:
            lines.append(f"编号:{index},助手回答:{text[:100]}")
    return "\n".join(lines)


@step_log("query_confirm.call_llm_confirm")
def call_llm_confirm(history_text, original_query):
    llm = get_llm_client(json_mode=True)
    prompt_text = load_prompt(
        "query_confirm", history_text=history_text, query=original_query
    )
    chain = llm | JsonOutputParser()
    result = chain.invoke([HumanMessage(content=prompt_text)])
    if not isinstance(result, dict):
        raise ValueError("query_confirm LLM 返回结果不是 JSON 对象")
    return result


@step_log("query_confirm.parse_confirm_result")
def parse_confirm_result(res_dict, original_query):
    intent = res_dict.get("intent")
    if intent not in INTENTS:
        if intent:
            logger.warning(f"非法 intent={intent}，降级为 parenting_qa")
        intent = "parenting_qa"

    if intent == "high_risk":
        risk_raw = res_dict.get("risk_type")
        risk_value = risk_raw.strip() if isinstance(risk_raw, str) else ""
        risk_type = risk_value if risk_value in RISK_TYPES else "other"
    else:
        risk_type = ""

    if intent == "parenting_qa":
        rewritten_raw = res_dict.get("rewritten_query")
        rewritten_query = (
            rewritten_raw.strip()
            if isinstance(rewritten_raw, str) and rewritten_raw.strip()
            else original_query
        )
    else:
        rewritten_query = ""

    filters = _empty_filters()
    raw_filters = res_dict.get("filters")
    if isinstance(raw_filters, dict):
        for field, allowed in (
            ("age_group", AGE_GROUPS),
            ("problem_type", PROBLEM_TYPES),
            ("content_type", CONTENT_TYPES),
        ):
            value = raw_filters.get(field)
            if isinstance(value, str) and value.strip() in allowed:
                filters[field] = value.strip()

    return {
        "intent": intent,
        "risk_type": risk_type,
        "rewritten_query": rewritten_query,
        "filters": filters,
    }


@step_log("query_confirm.save_user_chat_message")
def save_user_chat_message(state):
    try:
        save_chat_message(
            session_id=state.get("session_id", ""),
            role="user",
            text=state.get("original_query", ""),
            rewritten_query=state.get("rewritten_query", ""),
            intent="",
            filters=None,
            sources=[],
            image_urls=[],
        )
    except Exception as exc:
        logger.opt(exception=True).error(
            f"[{state.get('session_id')}] 保存 user 历史失败：{exc}"
        )


@node_log("node_query_confirm")
def node_query_confirm(state: QueryGraphState) -> QueryGraphState:
    # TODO 1. 登记运行中任务
    session_id = state.get("session_id", "")
    is_stream = bool(state.get("is_stream"))
    add_running_task(session_id, "node_query_confirm", is_stream)

    # TODO 2. 校验会话与问题
    session_id, original_query = validate_and_get_data(state)

    # TODO 3. 读取最近历史并格式化
    records = get_history_by_session_id(session_id)
    history_text = format_history_text(records)

    # TODO 4. 调用 LLM 识别意图/过滤/重写，失败重试 1 次
    result = None
    for attempt in (1, 2):
        try:
            raw = call_llm_confirm(history_text, original_query)
            result = parse_confirm_result(raw, original_query)
            break
        except Exception as exc:
            logger.opt(exception=True).error(
                f"[{session_id}] query_confirm LLM 第 {attempt} 次失败：{exc}"
            )
    if result is None:
        logger.error(f"[{session_id}] query_confirm 两次失败，使用降级结果")
        result = {
            "intent": "parenting_qa",
            "risk_type": "",
            "rewritten_query": original_query,
            "filters": _empty_filters(),
        }

    # TODO 5. 按意图分支写回 state
    state["history"] = records
    state["intent"] = result["intent"]
    state["risk_type"] = result["risk_type"]
    state["rewritten_query"] = result["rewritten_query"]
    state["filters"] = result["filters"]

    if result["intent"] == "high_risk":
        state["answer"] = load_prompt("safety_fallback")
        state["rewritten_query"] = ""
        state["filters"] = _empty_filters()
        state["sources"] = []
        state["image_urls"] = []
    elif result["intent"] == "out_of_scope":
        state["answer"] = load_prompt("out_of_scope_fallback")
        state["risk_type"] = ""
        state["rewritten_query"] = ""
        state["filters"] = _empty_filters()
        state["sources"] = []
        state["image_urls"] = []
    else:
        state.setdefault("answer", "")

    # TODO 6. 写入 user 历史（失败不阻断）
    save_user_chat_message(state)

    # TODO 7. 登记完成并返回
    add_done_task(session_id, "node_query_confirm", is_stream)
    logger.info(
        f"[{session_id}] 查询意图确认完成：intent={state['intent']}，"
        f"filters={state['filters']}"
    )
    return state
