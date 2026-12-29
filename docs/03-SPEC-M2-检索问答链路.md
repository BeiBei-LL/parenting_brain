# SPEC - M2 检索问答链路（v1.0 已审核冻结）

| 项 | 内容 |
|---|---|
| 模块编号 | M2 |
| 模块名称 | 检索问答链路（Query Pipeline + Query Service） |
| 文档版本 | v1.0（已审核冻结，2026-12-28） |
| 日期 | 2026-12-28 |
| 状态 | 已审核通过（Q1–Q10 全部采用默认，见 §10）→ 作为 Claude Code + DeepSeek 的实现依据；实现后回填验收结果 |
| 依赖 | M0 公共层（M1 已落地）、`docs/01-概要设计总纲.md` v1.0、`docs/02-数据对象设计.md` v1.0、M1 已入库数据 |
| 参考旧项目（只读） | `shopkeeper_brain/processor/query_processor/`（`main_graph.py`、`state.py`、7 个节点）、`shopkeeper_brain/api/query_serice.py`、`shopkeeper_brain/utils/sse_utils.py`、`shopkeeper_brain/utils/clients/mongo_history_utils.py`、`shopkeeper_brain/utils/lm/reranker_utils.py`、`shopkeeper_brain/common/prompt/{answer_out,hyde_prompt,rewritten_query_and_itemnames,rerank_text_refine}.prompt` |
| 下一步 | 审核通过后：阶段 4 交 Claude Code + DeepSeek 实现；再进入 M3 内容浏览页（`content.html` + `/contents`） |

> 本文档与 `docs/02-数据对象设计.md`（检索状态、检索中间对象、Mongo 历史、接口 DTO、兜底话术）保持完全一致；字段名、枚举值、集合名、SSE 事件结构均以数据对象设计为准，本文只做"落到文件与函数"的展开。

---

## 1. 模块目标与边界

### 1.1 做什么（MVP 必须）

| # | 目标 | 验收口径（见 §9） |
|---|---|---|
| G1 | 检索服务 `api/query_service.py` 在 8001 端口跑起来 | `/health`、`/chat.html` 返回 200 |
| G2 | `node_query_confirm` 一次 LLM 调用完成：意图识别（`parenting_qa` / `out_of_scope` / `high_risk`）、风险类型 `risk_type`、过滤条件 `filters` 抽取、结合历史的问题重写 `rewritten_query`；并把 user 消息写入 Mongo | state 中 4 个字段正确；Mongo 有 user 记录 |
| G3 | 高风险（D8）与非育儿问题走**固定话术短路**：不检索、不调 LLM 生成，直接进 `node_answer_output` 推送并写历史 | `answer == safety_fallback` / `out_of_scope_fallback` 原文；`sources=[]`；日志无检索与生成 |
| G4 | `node_search_embedding`：BGE-M3 混合检索（dense+sparse，`parenting_chunks`）+ 元数据标量过滤（具体值自动并入「通用」） | `embedding_chunks` 非空；来源元数据合法 |
| G5 | `node_search_embedding_hyde`：LLM 生成假设性回答 → 混合检索（同一过滤表达式） | `hyde_embedding_chunks` 反映 HyDE 召回 |
| G6 | `node_web_search_mcp`：MVP 固定返回 `[]`（`WEB_SEARCH_ENABLED=false` 时不联网；开关打开也仅记录告警，MVP 不接 MCP） | `web_search_docs == []` |
| G7 | `node_rrf`：对多路结果做 RRF 融合去重，输出 `rrf_chunks` | 去重正确、`__rrf_score__` / `retrieval_sources` 正确 |
| G8 | `node_rerank`：Cross-Encoder 打分 + 断崖动态 TopK，输出 `reranked_docs` | `__rerank_score__` 存在且降序；TopK 在 1–10 之间 |
| G9 | `node_answer_output`：组装含来源元数据的 prompt，生成**结构化育儿答案**（详细解释 / 方法建议 / 沟通话术 / 注意事项 / 参考来源）；流式推送 delta；写 `sources`、`image_urls`、`prompt`、`answer`；写 assistant 历史 | 答案含五个小标题；SSE 收到 delta 与 final；Mongo 有 assistant 记录（含 `sources`） |
| G10 | 接口：`POST /query`（流式/非流式）、`GET /stream/{session_id}`（SSE）、`GET /history/{session_id}`、`DELETE /history/{session_id}` | 见 §5、§9 |
| G11 | 页面 `page/chat.html`：原生 HTML 聊天页，可发问、流式展示答案、展示来源卡片、新会话/清空历史、刷新后加载历史 | 浏览器可见流式输出与来源卡片 |

### 1.2 不做什么（划清边界）

- 不做 `content.html`、`/contents`、`/contents/{doc_id}`（属于 M3 内容浏览）。
- 不做 MCP 真实联网搜索（无 `MCP_*` 环境变量；开关只保留语义）。
- 不做登录 / 多用户 / 会话权限；不做任务状态持久化（内存态，重启丢失，D7）。
- 不做 Ragas 评估（M4 可选）；不改导入模块（`processor/import_processor/`、`api/file_import_service.py`、`page/import.html`）与 M1 已冻结文档。
- 不重排时调用 `parenting_docs` 文档向量做文档级召回（预留，不在 M2）。
- 不引入前端框架、不引 CDN 资源；`chat.html` 只用原生 HTML/CSS/JS。
- 不在节点里写死任何 Key / URL / 模型路径 / 集合名。

### 1.3 上下游依赖图

```text
page/chat.html
   │ POST /query {query, session_id, is_stream}
   ▼
api/query_service.py  (8001)
   │ create_sse_queue → BackgroundTasks(run_query_graph) / 同步调用
   ▼
processor/query_processor/main_graph.py  (query_app)
   │
   ├─ node_query_confirm ── 读历史(Mongo) / LLM(qwen-flash JSON) / 写 user 历史
   │        │ 已有 answer（兜底）──────────────────────────────┐
   │        │ 否则并行三路                                       │
   │        ├─ node_search_embedding      (BGE-M3 + Milvus + filters)
   │        ├─ node_search_embedding_hyde (LLM 假设答案 + BGE-M3 + Milvus + filters)
   │        └─ node_web_search_mcp        (MVP 返回 [])
   │                 │ 三路 → RRF
   │        node_rrf → node_rerank → node_answer_output ◄────────┘
   │                                   │ delta/final (SSE 队列) / 写 assistant 历史
   ▼
外部依赖：Milvus(parenting_chunks, :19530)、MongoDB(parenting_kb.chat_history, :27017)、
         BGE-M3(本地权重)、bge-reranker-large(本地权重)、百炼 qwen-flash
```

---

## 2. 核心流程

### 2.1 端到端步骤

| 步 | 位置 | 动作 | 写入 state |
|---|---|---|---|
| 1 | `page/chat.html` | 用户输入 → `POST /query {query, session_id, is_stream:true}`；`session_id` 由前端生成并保存在 `localStorage` | — |
| 2 | `api/query_service.py` `POST /query` | 校验 `query` 非空；`session_id` 不传则生成 `uuid4`；流式：`create_sse_queue(session_id)` + `BackgroundTasks.add_task(run_query_graph, ...)`，立即返回 `{"session_id", "status":"processing"}` | — |
| 3 | `api/query_service.py` `run_query_graph` | `clear_task(session_id)` → `update_task_status(PROCESSING, is_stream)` → `create_query_default_state(...)` → `query_app.invoke(init_state)`；完成后 `COMPLETED`；流式推 `final`；异常 → `FAILED` + 推 `error`（非流式抛给接口返回 500） | 初始化全部字段 |
| 4 | `node_query_confirm` | 校验 `session_id`/`original_query` → 读最近 10 条历史（正序）→ LLM 意图/过滤/重写 → 高风险/非育儿写固定 `answer`；正常育儿写 `rewritten_query`/`filters`；保存 user 消息到 Mongo | `history`、`intent`、`risk_type`、`rewritten_query`、`filters`、可能 `answer` |
| 5 | 条件边 `route_after_confirm` | `state["answer"]` 非空 → `node_answer_output`；否则并行进入三路检索 | — |
| 6 | `node_search_embedding` | `rewritten_query` → BGE-M3 → hybrid_search（dense 0.5 / sparse 0.5，带过滤表达式，limit 10）→ 扁平化 `ChunkHit`（`retrieval_source="hybrid"`） | `embedding_chunks` |
| 7 | `node_search_embedding_hyde` | LLM 生成假设性回答 → `"问题:"+rewritten_query+"\n假设性回答:"+hyde_answer` → BGE-M3 → hybrid_search（同一过滤表达式，limit 10）→ `ChunkHit`（`retrieval_source="hyde"`） | `hyde_embedding_chunks` |
| 8 | `node_web_search_mcp` | MVP：直接返回 `[]`（详见 §3.5） | `web_search_docs` |
| 9 | `node_rrf` | 三路结果加权 RRF（k=60，权重 0.5/0.5，web 非空才参与）→ 按 `chunk_id` 去重 → 降序截断 limit 10 | `rrf_chunks` |
| 10 | `node_rerank` | `rrf_chunks`（+web）→ 超长文本用 LLM 精简（≤512 token 窗口）→ `FlagReranker.compute_score(normalize=True)` → 降序 → 断崖动态 TopK（1–10） | `reranked_docs` |
| 11 | `node_answer_output` | 若 `answer` 已存在（兜底）→ 不调 LLM，流式推一次 delta（固定话术）；否则 `reranked_docs` 为空 → `no_result_fallback` 固定话术；否则拼 prompt → LLM（流式/非流式）→ 提取 `image_urls`、组装 `sources` → 写 assistant 历史 → 推 final 或不推（接口层推） | `prompt`、`answer`、`sources`、`image_urls` |
| 12 | `api/query_service.py` | 图结束后流式推 `final`（`answer/status/intent/sources/image_urls`）；非流式返回 `QueryResponse` | — |
| 13 | `page/chat.html` | 建立 `EventSource("/stream/{session_id}")`，监听 `ready`/`progress`/`delta`/`final`/`error`，渲染答案与来源卡片 | — |
| 14 | `GET /history/{session_id}` | 前端刷新时加载历史（正序）；`DELETE /history/{session_id}` 清空 | — |

### 2.2 图结构（LangGraph）

```python
builder = StateGraph(state_schema=QueryGraphState)

builder.add_node("node_query_confirm", node_query_confirm)
builder.add_node("node_search_embedding", node_search_embedding)
builder.add_node("node_search_embedding_hyde", node_search_embedding_hyde)
builder.add_node("node_web_search_mcp", node_web_search_mcp)
builder.add_node("node_rrf", node_rrf)
builder.add_node("node_rerank", node_rerank)
builder.add_node("node_answer_output", node_answer_output)

builder.add_edge(START, "node_query_confirm")

def route_after_confirm(state: QueryGraphState):
    # 高风险 / 非育儿 → 固定话术短路
    if state.get("answer"):
        return "node_answer_output"
    # 正常育儿 → 三路并行（super step）
    return ["node_search_embedding", "node_search_embedding_hyde", "node_web_search_mcp"]

builder.add_conditional_edges(
    "node_query_confirm",
    route_after_confirm,
    {
        "node_answer_output": "node_answer_output",
        "node_search_embedding": "node_search_embedding",
        "node_search_embedding_hyde": "node_search_embedding_hyde",
        "node_web_search_mcp": "node_web_search_mcp",
    },
)

builder.add_edge("node_search_embedding", "node_rrf")
builder.add_edge("node_search_embedding_hyde", "node_rrf")
builder.add_edge("node_web_search_mcp", "node_rrf")
builder.add_edge("node_rrf", "node_rerank")
builder.add_edge("node_rerank", "node_answer_output")
builder.add_edge("node_answer_output", END)

query_app = builder.compile()
```

要点：
- 并行三路是 LangGraph 的 super step：三路都完成后才进入 `node_rrf`。
- 条件边返回**列表**（`["a","b","c"]`）表示并行分发；返回单个字符串表示只走一路。
- 旧项目 `after_node_item_name_confirm` 用 `return "a","b","c"`（元组）也能跑，新实现统一用列表并写清明细映射。

### 2.3 任务状态机（内存态，`utils/task_utils.py`）

| 阶段 | status | 说明 |
|---|---|---|
| `POST /query` 进入后台/同步前 | `processing` | `update_task_status(session_id, TASK_STATUS_PROCESSING, is_stream)`；流式会推 `progress` |
| 图执行完成 | `completed` | 流式推 `final`；非流式直接返回 |
| 任一步异常 | `failed` | 记 `logger.error(..., exc_info=True)`；流式推 `error` |

- 每个节点：`add_running_task(session_id, 节点名, is_stream)` → 处理 → `add_done_task(session_id, 节点名, is_stream)`（`is_stream=True` 时 `task_utils._push_progress` 会自动推 `progress` 事件）。
- `task_utils._NODE_NAME_TO_CN` 需补 M2 节点映射（见 §4.5）。
- `clear_task(session_id)` 在每次 `run_query_graph` 开头调用，避免同 session 上一次的 done 列表残留。

### 2.4 SSE 事件序列（`GET /stream/{session_id}`）

**正常流式**：

```text
event: ready        data: {}
event: progress     data: {"status":"processing","done_list":[...],"running_list":[...]}   (多次，来自 task_utils)
event: delta        data: {"delta":"当孩子"}(多次)
event: delta        data: {"delta":"发脾气时……"}
event: progress     data: {...}   (node_answer_output 完成)
event: final        data: {"answer":"完整答案","status":"completed","intent":"parenting_qa","sources":[...],"image_urls":[]}
```

**短路线（高风险/非育儿）**：

```text
event: ready        data: {}
event: progress     data: {...}
event: delta        data: {"delta":"<固定话术全文>"}     (仅 1 次，由 node_answer_output 推送)
event: final        data: {"answer":"<固定话术全文>","status":"completed","intent":"high_risk","sources":[],"image_urls":[]}
```

**异常**：

```text
event: error        data: {"error":"错误信息"}
```

> 连接规范：`StreamingResponse(sse_generator(session_id, request), media_type="text/event-stream")`；每帧格式 `event: {name}\ndata: {json}\n\n`；`create_sse_queue` 每次新建队列（同 session 重复提问时替换旧队列）；生成器结束 `finally` 里 `remove_sse_queue(session_id)`；客户端断开（`request.is_disconnected()`）静默退出。

---

## 3. 核心处理逻辑

### 3.1 检索服务与任务编排（`api/query_service.py`）

文件头部（必须在所有 `from common/...` 之前）：

```python
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
```

**`run_query_graph(session_id: str, user_query: str, is_stream: bool) -> dict`**

1. `clear_task(session_id)`；`update_task_status(session_id, TASK_STATUS_PROCESSING, is_stream)`。
2. `init_state = create_query_default_state(session_id=session_id, is_stream=is_stream, original_query=user_query)`。
3. `final_state = query_app.invoke(init_state)`。
4. `update_task_status(session_id, TASK_STATUS_COMPLETED, is_stream)`。
5. 若 `is_stream`：`push_to_session(session_id, SSEEvent.FINAL, {"answer": final_state.get("answer",""), "status": "completed", "intent": final_state.get("intent",""), "sources": final_state.get("sources", []), "image_urls": final_state.get("image_urls", [])})`。
6. 返回 `final_state`。
7. 异常：`update_task_status(session_id, TASK_STATUS_FAILED, is_stream)`；`logger.error(f"[{session_id}] 检索图执行失败：{e}", exc_info=True)`；若 `is_stream` → `push_to_session(session_id, SSEEvent.ERROR, {"error": str(e)})`，返回 `None`；非流式：**重新抛出**异常，由 `POST /query` 捕获并返回 HTTP 500 `{"error": str(e)}`。

**`POST /query`（路由函数 `query`）**

1. `user_query = query_request.query.strip()`；为空 → `HTTPException(status_code=400, detail=...)`？统一错误体用 `JSONResponse(status_code=400, content={"error": "query 不能为空"})`（本项目错误响应统一 `{"error": "..."}`，见 §5.3）。
2. `session_id = query_request.session_id or str(uuid.uuid4())`（`session_id` 为空串也视为未传）。
3. `is_stream = query_request.is_stream`。
4. 流式：`create_sse_queue(session_id)` → `background_tasks.add_task(run_query_graph, session_id=session_id, user_query=user_query, is_stream=True)` → 返回 `{"session_id": session_id, "status": "processing"}`。
5. 非流式：同步调用 `run_query_graph(...)`：
   - 成功 `final_state` → 返回 `QueryResponse`：
     `{"session_id", "answer": final_state.get("answer",""), "intent": final_state.get("intent",""), "sources": final_state.get("sources", []), "image_urls": final_state.get("image_urls", []), "status": "completed"}`；
   - 异常 → HTTP 500 `{"error": "..."}`（注意新建的 `HTTPException` 会返回 `{"detail": ...}`，所以用 `JSONResponse` 返回统一结构）。

**其余路由**

| 路由 | 逻辑 |
|---|---|
| `GET /chat.html` | `FileResponse(PROJECT_ROOT / "page" / "chat.html", media_type="text/html")` |
| `GET /health` | `{"status": "ok"}` |
| `GET /stream/{session_id}` | `queue = get_sse_queue(session_id)`；为空 → `JSONResponse(status_code=404, content={"error": "会话不存在或已结束"})`；否则 `StreamingResponse(sse_generator(session_id, request), media_type="text/event-stream")` |
| `GET /history/{session_id}` | `records = get_recent_messages(session_id, limit=50)`（正序）；组装 `messages`：`role`、`text`、`intent`（user 为 `""`）、`sources`、`image_urls`、`ts`（`rewritten_query` 可选附上）；响应 `{"session_id": session_id, "messages": messages}`；无记录返回 `messages: []` |
| `DELETE /history/{session_id}` | `deleted = clear_history(session_id)` → `{"session_id": session_id, "deleted_count": deleted}` |

- 入口：`if __name__ == "__main__": uvicorn.run(app, host="127.0.0.1", port=8001)`。
- CORS：`app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])`（与导入服务一致）。
- 请求模型：`QueryRequest`（`query: str = Field(..., min_length=1, description="用户问题")`、`session_id: str | None = Field(None, ...)`、`is_stream: bool = Field(True, ...)`）。

### 3.2 `node_query_confirm`（新增，替代旧 `node_item_name_confirm`）

**输入**：`state["session_id"]`、`state["original_query"]`、`state["is_stream"]`
**输出**：`history`、`intent`、`risk_type`、`rewritten_query`、`filters`、可能已有 `answer`（兜底）；Mongo 写入 user 消息

**步骤**：

1. `validate_and_get_data(state)`：`session_id` 与 `original_query` 任一为空 → `logger.error` + `raise ValueError("session_id 或 original_query 为空，无法继续")`。返回 `(session_id, original_query)`。
2. `get_history_by_session_id(session_id)`：`get_recent_messages(session_id, limit=HISTORY_LIMIT)`（`HISTORY_LIMIT=10`，返回**时间正序**）。**不过滤**历史（与旧项目过滤 `item_names` 不同）。
3. `format_history_text(records)`：按 `enumerate(records, start=1)` 拼行；user：`编号:{i},用户提问:{text}`；assistant：`编号:{i},助手回答:{text[:100]}`（超长截断）。无历史 → `"没有历史对话记录"`。
4. `call_llm_confirm(history_text, original_query)`：
   - `llm = get_llm_client(json_mode=True)`；`prompt_text = load_prompt("query_confirm", history_text=history_text, query=original_query)`；
   - `chain = llm | JsonOutputParser()`；`res_dict = chain.invoke([HumanMessage(content=prompt_text)])`；
   - 返回 `dict`；解析异常/非 dict 由上层捕获重试。
5. `parse_confirm_result(res_dict, original_query)` → 规范化（`@step_log`）：
   - `intent`：在 `("parenting_qa","out_of_scope","high_risk")` 内则采用，否则 `"parenting_qa"`，记 warning。
   - `risk_type`：仅当 `intent=="high_risk"` 时取 `("self_harm","abuse","sexual_abuse","medical_emergency","other")` 内的值，非法/空 → `"other"`；其他意图 → `""`。
   - `rewritten_query`：`intent=="parenting_qa"` 时取非空字符串（`strip()`），为空/非字符串 → `original_query`；其他意图 → `""`。
   - `filters`：固定三键 `{"age_group": None, "problem_type": None, "content_type": None}`；仅接受属于 `AGE_GROUPS` / `PROBLEM_TYPES` / `CONTENT_TYPES`（来自 `common/constants/enums.py`）的非空字符串，否则 `None`（**不做 `normalize_*` 归一到"其他"**，非法查询过滤直接丢弃）。若 LLM 给成字符串（如 `"3-6岁"` 而不是 dict），整体按全 `None` 处理。
6. **LLM 失败兜底（Q2）**：`for attempt in (1, 2)` 调 `call_llm_confirm` + `parse_confirm_result`；两次都异常 → 记 `logger.error(..., exc_info=True)`，使用降级结果 `{"intent":"parenting_qa","risk_type":"","rewritten_query":original_query,"filters":全 None}`，**任务不失败，继续正常检索**。
7. **意图分支**：
   - `intent == "high_risk"`：`answer = load_prompt("safety_fallback")`（**不传 kwargs**，固定话术原样）；`rewritten_query=""`；`filters` 全 `None`。
   - `intent == "out_of_scope"`：`answer = load_prompt("out_of_scope_fallback")`；`risk_type=""`；`rewritten_query=""`；`filters` 全 `None`。
   - `intent == "parenting_qa"`：`answer` 保持为空（不写该键），按第 5 步结果写 `rewritten_query`、`filters`。
8. 写 state：`state["history"] = records`、`state["intent"]`、`state["risk_type"]`、`state["rewritten_query"]`、`state["filters"]`；`answer` 非空时 `state["answer"] = answer`、`state["sources"] = []`、`state["image_urls"] = []`。
9. `save_user_chat_message(state)`：`save_chat_message(session_id=..., role="user", text=original_query, rewritten_query=state["rewritten_query"], intent="", filters=None（函数内归一为全 None）, sources=[], image_urls=[])`。**历史写入失败不阻断主流程**：捕获异常记 `logger.error`，继续。
10. `add_done_task(...)`；`return state`。

**节点模板**：`@node_log("node_query_confirm")` + 7 步 TODO（`add_running_task` → 校验 → 读历史 → LLM → 分支/写 state → 存历史 → `add_done_task`）。

### 3.3 `node_search_embedding`（改造旧 `node_search_embedding`）

**输入**：`state["rewritten_query"]`、`state["filters"]`、`state["is_stream"]`
**输出**：`{"embedding_chunks": list[ChunkHit]}`（并原地更新 state；见 §4.1）

1. `validate_and_get_data(state)`：`rewritten_query` 为空 → `raise ValueError`；`filters = state.get("filters") or {}`。
2. `embedding = generate_embeddings([rewritten_query])` → `dense = embedding["dense"][0]`、`sparse = embedding["sparse"][0]`。
3. `expr = build_filter_expr(filters)`（§3.9）；`reqs = create_hybrid_search_requests(dense_vector=dense, sparse_vector=sparse, expr=expr, limit=RETRIEVAL_TOP_K)`（`RETRIEVAL_TOP_K=10`）。
4. `response = hybrid_search(client=get_milvus_client(), collection_name=milvus_config.chunks_collection, reqs=reqs, ranker_weights=(0.5, 0.5), norm_score=True, limit=RETRIEVAL_TOP_K, output_fields=list(CHUNK_OUTPUT_FIELDS))`。
5. `flatten_hits(response, retrieval_source="hybrid")`：
   - `hybrid_search` 返回结构 `[[{id, distance, entity{...}}, ...], ...]`；取 `response[0]`；为空/异常返回 `[]`（`hybrid_search` 失败时返回 `None`，处理为 `[]` 记 warning）。
   - 每条：`entity = item.get("entity") or {}`；`chunk = dict(entity)`；`chunk["chunk_id"] = chunk.get("chunk_id") or str(item.get("id", ""))`；`chunk["score"] = float(item.get("distance", 0.0))`；`chunk["retrieval_source"] = "hybrid"`；缺 `chunk_id` 跳过。
   - `part` 保证是 `int`。
6. 写 `state["embedding_chunks"] = chunks`；`add_done_task`；返回 state（节点返回 `{"embedding_chunks": chunks}` 亦可，`main_graph` 会合并进 state；为与开发规范一致，**节点内赋值并 return state**）。

### 3.4 `node_search_embedding_hyde`（改造旧 `node_search_embedding_hyde`）

1. 校验同上（`rewritten_query` 非空）。
2. `call_llm_hyde(rewritten_query)`：`llm = get_llm_client()`（非 JSON 模式）；`prompt_text = load_prompt("hyde_prompt", rewritten_query=rewritten_query)`；`chain = llm | StrOutputParser()`；`hyde_answer = chain.invoke([HumanMessage(content=prompt_text)])`。返回文本（strip）。
   - **异常降级（Q5）**：LLM 调用异常 → 记 `logger.error`，**返回 `None`**；节点内 `hyde_embedding_chunks=[]` 并 `add_done_task` 后正常返回，不阻断另一路 embedding 检索（`node_rrf` 至少一路非空即可）。
3. 拼接嵌入文本：`f"问题:{rewritten_query}\n假设性回答:{hyde_answer}"` → `generate_embeddings([...])`。
4. 与 §3.3 相同的 `expr = build_filter_expr(state.get("filters") or {})`、`create_hybrid_search_requests(expr=expr, limit=RETRIEVAL_TOP_K)`、`hybrid_search(..., limit=RETRIEVAL_TOP_K, output_fields=CHUNK_OUTPUT_FIELDS)`。
5. `flatten_hits(response, retrieval_source="hyde")`。
6. 写 `state["hyde_embedding_chunks"]`；`add_done_task`；`return state`。

### 3.5 `node_web_search_mcp`（MVP 占位）

1. `validate_and_get_data(state)`：`rewritten_query` 非空（为空 raise ValueError，与其它节点一致）。
2. 读开关 `query_config.web_search_enabled`（`common/config/query_config.py`，`WEB_SEARCH_ENABLED` 默认 `False`）。
3. 无论开关真假：记录日志——`False`：`logger.info("MCP 联网搜索已关闭（WEB_SEARCH_ENABLED=false），返回空列表")`；`True`：`logger.warning("MCP 联网搜索在 MVP 未接入，返回空列表")`。
4. `state["web_search_docs"] = []`；`add_done_task`；`return state`。
5. **不引入** `agents.mcp` / `MCPServerStreamableHttp`，不请求任何外部网络。

### 3.6 `node_rrf`（改造旧 `node_rrf`）

**输入**：`state["embedding_chunks"]`、`state["hyde_embedding_chunks"]`、`state["web_search_docs"]`
**输出**：`state["rrf_chunks"]`

1. `validate_and_get_data(state)`：三路全为空 → `logger.warning("三路检索结果均为空，RRF 输出空列表")`，`state["rrf_chunks"]=[]`，`add_done_task`，返回 state（**不 raise**，由 `node_rerank`/`node_answer_output` 走空结果兜底）。任一路为空不报错（与旧项目要求两路都非空不同）。
2. 组装权重列表 `data_list`（只放非空路）：
   - `WEB_SEARCH` 关闭（`web_search_docs` 为空）：`[(0.5, embedding_chunks), (0.5, hyde_embedding_chunks)]`（只放非空项；单路时权重视为 1.0）。
   - `web_search_docs` 非空（预留）：`[(0.45, embedding_chunks), (0.45, hyde_embedding_chunks), (0.10, web_search_docs)]`（仅放非空项）。
3. `use_rrf_rank(data_list, k=RRF_K(60), limit=RRF_LIMIT(10))`：
   - `score_dict: dict[str, float]`、`chunk_dict: dict[str, dict]`、`sources_map: dict[str, list[str]]`。
   - 遍历 `(weight, chunks)`，`for rank, chunk in enumerate(chunks, start=1)`：
     - `chunk_id = chunk.get("chunk_id")`；为空 → warning 跳过。
     - `rrf_score = weight * (1.0 / (k + rank))`；`score_dict[chunk_id] = score_dict.get(chunk_id, 0.0) + rrf_score`。
     - `chunk_dict[chunk_id] = chunk`（同 id 保留**首次**出现的 chunk，字段完整）。
     - 记 `retrieval_sources`：来源取 `chunk.get("retrieval_source") or chunk.get("type") or ""`；非空且不在列表则 append。
   - 组装输出：`new_chunk = dict(chunk_dict[cid])`；`new_chunk["score"] = score_dict[cid]`；`new_chunk["__rrf_score__"] = score_dict[cid]`；`new_chunk["retrieval_sources"] = sources_map[cid]`；保留原 `retrieval_source`。
   - 按 `__rrf_score__` 降序排序，截断 `[:limit]`。
4. 写 `state["rrf_chunks"] = rrf_chunks`；`add_done_task`；`return state`。

### 3.7 `node_rerank`（改造旧 `node_rerank`）

**输入**：`state["rrf_chunks"]`、`state["web_search_docs"]`（MVP 为空）、`state["rewritten_query"]`
**输出**：`state["reranked_docs"]`

1. `validate_and_get_data(state)`：`rewritten_query` 为空 → `raise ValueError`；`rrf_chunks` 与 `web_search_docs` 都为空 → `logger.warning("无可重排内容")`，`state["reranked_docs"]=[]`，`add_done_task`，返回 state（**不 raise**）。
2. `merge_items(rrf_chunks, web_search_docs)` → `merged_list`（每项为 dict）：
   - 对每个 `rrf_chunk`：`item = dict(chunk)`；`item["text"] = chunk.get("content", "")`；`item["type"] = "milvus"`；`item["url"] = chunk.get("source_url", "")` 或 `""`；`item["title"] = chunk.get("title") or chunk.get("article_title") or ""`。
   - 对每个 `web_doc`（MVP 无）：`{"title": doc.get("title",""), "text": doc.get("snippet",""), "content": doc.get("snippet",""), "type": "web", "url": doc.get("url",""), "score": 0.0, "__rrf_score__": 0.0, "source_url": doc.get("url","")}`。
3. `create_question_answer_pair(merged_list, rewritten_query)`（沿用旧逻辑，常量放 `common/constants/query_constants.py`）：
   - `question_token_len = compute_token_number(rewritten_query)`。
   - 每条：`answer = item["text"]`；`answer_token_len = compute_token_number(answer)`；若 `answer_token_len > RERANK_MAX_INPUT_TOKENS - 4 - question_token_len`（512 窗口）：
     `char_length = max(int((RERANK_MAX_INPUT_TOKENS - 4 - question_token_len) / RERANK_SUMMARY_CHAR_RATIO), RERANK_MIN_SUMMARY_CHARS)`；
     `llm = get_llm_client()`；`prompt = load_prompt("rerank_text_refine", question=rewritten_query, answer=answer, limit=char_length)`；`answer = (llm | StrOutputParser()).invoke([HumanMessage(content=prompt)])`；`item["text"] = answer`（压缩后的文本用于打分与后续回答）。
     - 压缩失败（LLM 异常）→ 记 warning，直接用截断：`answer[:char_length]`。
   - 返回 `[[rewritten_query, item["text"]], ...]`。
4. `score_and_sort(merged_list, pairs)`：
   - `reranker = get_reranker_model()`（`utils/lm/reranker_utils.py`，`FlagReranker(model_name_or_path=reranker_config.bge_reranker_large, device=..., use_fp16=...)` 懒加载单例）；
   - `scores = reranker.compute_score(pairs, normalize=True)`；若 `scores` 是 float（只有 1 对时 FlagEmbedding 返回标量）→ 包装成 `[scores]`；
   - 对 `score, item in zip(scores, merged_list)`：`item["score"] = float(score)`；`item["__rerank_score__"] = float(score)`；
   - `merged_list.sort(key=lambda c: c.get("__rerank_score__", 0.0), reverse=True)`。
5. `dynamic_topk(merged_list)`（常量：`RERANK_MAX_TOPK=10`、`RERANK_MIN_TOPK=1`、`RERANK_GAP_ABS=0.5`、`RERANK_GAP_RATIO=0.25`）：
   - `max_topk = min(RERANK_MAX_TOPK, len(merged_list))`；`topk = max_topk`；
   - `for i in range(RERANK_MIN_TOPK - 1, max_topk - 1)`：`cur = merged_list[i].get("__rerank_score__", 0.0)`、`nxt = merged_list[i+1].get("__rerank_score__", 0.0)`；`abs_gap = cur - nxt`；`ratio = abs_gap / cur if cur > 0 else 0.0`；`if abs_gap > RERANK_GAP_ABS or ratio > RERANK_GAP_RATIO: topk = i + 1; break`；
   - 返回 `merged_list[:topk]`。
6. **重排失败降级（Q5）**：`get_reranker_model()` 加载失败或 `compute_score` 抛异常 → `logger.error(..., exc_info=True)`；`state["reranked_docs"] = merged_list[:RERANK_FALLBACK_TOPK]`（`RERANK_FALLBACK_TOPK=5`，`__rerank_score__` 补 `0.0`，保留 `__rrf_score__` 与 `score`=rrf 分），`add_done_task`，返回 state。
7. 正常：`state["reranked_docs"] = reranked_docs`；`add_done_task`；`return state`。

### 3.8 `node_answer_output`（改造旧 `node_answer_output`）

**输入**：`state` 全量
**输出**：`prompt`、`answer`、`sources`、`image_urls`；流式 delta；Mongo assistant 消息

1. `add_running_task(...)`。
2. `has_answer = bool(state.get("answer"))`。
3. **分支 A：已有 `answer`（高风险 / 非育儿短路）**
   - 不校验 `reranked_docs`、不调 LLM。
   - 若 `is_stream`：`push_to_session(session_id, SSEEvent.DELTA, {"delta": state["answer"]})`（**只推一次全文**）。
   - `state["sources"] = []`；`state["image_urls"] = []`；`state["prompt"]` 保持 `""`。
   - 写 assistant 历史（§3.8 第 9 步）；`add_done_task`；`return state`。
4. **分支 B：无 `answer`**
   - `validate_and_get_data(state)`：`session_id`、`rewritten_query` 非空（缺失 → `raise ValueError`）。
   - `reranked_docs = state.get("reranked_docs") or []`。
   - **B1 空结果（Q6/Q7）**：`reranked_docs` 为空 → `state["answer"] = load_prompt("no_result_fallback")`；`state["sources"] = []`；`state["image_urls"] = []`；`state["prompt"] = ""`；若 `is_stream` 一次性推 `delta`（同分支 A）；写历史；`add_done_task`；`return state`（不调 LLM）。
   - **B2 正常生成**：
     1. `history_text = format_history_text(state.get("history") or [])`（复用 confirm 的同一规则：user `text`、assistant `text[:100]`）。
     2. `context = build_context(reranked_docs)`：每条输出
        `f"标题:{doc.get('title','')},来源类型:{'联网搜索' if doc.get('type')=='web' else '向量数据库'},置信度:{doc.get('__rerank_score__', doc.get('score', 0.0)):.4f},文章标题:{doc.get('article_title','')},内容类型:{doc.get('content_type','')},年龄段:{doc.get('age_group','')},问题类型:{doc.get('problem_type','')},场景:{doc.get('scenario','')},内容:{doc.get('text','')}\n"`。
     3. `prompt_text = load_prompt("answer_out", context=context, history=history_text, question=rewritten_query)`；`state["prompt"] = prompt_text`。
     4. 生成：
        - 流式：`llm = get_llm_client()`；`for chunk in llm.stream([HumanMessage(content=prompt_text)]): delta = chunk.content or ""; if delta: push_to_session(session_id, SSEEvent.DELTA, {"delta": delta}); answer += delta`。
        - 非流式：`answer = llm.invoke([HumanMessage(content=prompt_text)]).content`。
        - LLM 异常 → 向上抛出（接口层置 `failed` 并推 `error`）。
     5. `image_urls = extract_image_urls(reranked_docs)`：
        - 正则 `r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)"` 从每条 `doc.get("text","")` 提取；`doc.get("url","")` 以 `.jpg/.jpeg/.png/.gif/.svg/.webp`（小写比较，忽略 `?` 后参数）结尾也加入；按出现顺序去重。
     6. `sources = build_sources(reranked_docs)`：按 `chunk_id` 去重、最多 `MAX_SOURCES(5)` 条、保持顺序；每条字段严格为 `SourceRef`（§4.2）；缺 `chunk_id` 的跳过。
     7. 写 state：`state["answer"] = answer`、`state["sources"] = sources`、`state["image_urls"] = image_urls`。
5. **保存 assistant 历史**（所有分支都要执行，但只在 `has_answer` 或 B2 写；B1 也写）：
   `save_chat_message(session_id=..., role="assistant", text=state["answer"], rewritten_query=state.get("rewritten_query",""), intent=state.get("intent","parenting_qa"), filters=state.get("filters"), sources=state.get("sources", []), image_urls=state.get("image_urls", []))`；写入异常捕获记 error，不阻断。
6. `add_done_task(...)`；`return state`。

> **注意**：`final` 事件由接口层 `run_query_graph` 统一推送（含 `intent`/`sources`/`image_urls`），节点内只推 `delta`，不要重复推 `final`。

### 3.9 过滤表达式构造（`utils/clients/milvus_utils.py::build_filter_expr`）

- 输入 `filters: dict | None`，输出 `str | None`。
- 规则（与数据对象设计 §6.3 一致）：
  - `age_group`、`problem_type`：非空字符串 → `expand_filter_value(v)`（来自 `common/constants/enums.py`），得到 1~2 个值；生成 `f"{field} in [\"v1\", \"v2\"]"`（值经 `escape_milvus_string`）；`"通用"`/`"其他"` 扩展结果只有一个值 → `f'{field} == "v"'`。
  - `content_type`：非空字符串 → `f'content_type == "{escaped}"'`（精确匹配，不并入通用）。
  - 多个条件用 `" and "` 连接；全部为空/`filters` 为 `None` → 返回 `None`。
- 示例：`{"age_group":"3-6岁","problem_type":"情绪管理","content_type":None}` → `age_group in ["3-6岁", "通用"] and problem_type in ["情绪管理", "通用"]`。
- 非法值（不在枚举内）直接忽略该条件（或节点层已置 `None`，这里再兜一层 `if not v: continue`）。

### 3.10 历史记录读写（`utils/clients/mongo_history_utils.py`）

沿用旧项目结构（单例 `HistoryMongoTool`），按数据对象设计 §10 改造：

| 函数 | 行为 |
|---|---|
| `get_history_mongo_tool()` | 懒加载单例；`MongoClient(mongo_config.mongo_url)`；库 `mongo_config.db_name`；集合 **`chat_history`**；建索引 `[("session_id", 1), ("ts", -1)]`；失败记 warning（首次调用再重试） |
| `save_chat_message(session_id, role, text, rewritten_query="", intent="", filters=None, sources=None, image_urls=None, message_id=None) -> str` | 组装文档（§4.3 字段）；`filters` 缺省补 `{"age_group": None, "problem_type": None, "content_type": None}`；`sources`/`image_urls` 缺省 `[]`；`ts = datetime.now().timestamp()`；无 `message_id` 用 `insert_one` 返回 `str(inserted_id)`；有则 `update_one` |
| `get_recent_messages(session_id, limit=10) -> list[dict]` | `find({"session_id": session_id}).sort("ts", DESCENDING).limit(limit)` → `list(cursor)` → **`reverse()` 后返回时间正序**（修正旧实现倒序问题）；异常记 error 返回 `[]` |
| `clear_history(session_id) -> int` | `delete_many({"session_id": session_id})`，返回 `deleted_count`；异常返回 `0` |
| `update_message_sources(ids, sources) -> int` | 预留（旧 `update_message_item_names` 改名），M2 可不调用 |

- 配置：`common/config/mongo_config.py`（`mongo_url=os.getenv("MONGO_URL","")`、`db_name=os.getenv("MONGO_DB_NAME","parenting_kb")`）；集合名作为常量 `HISTORY_COLLECTION = "chat_history"`（不另加环境变量）。
- `common/config/__init__.py` 已统一 `load_dotenv`，本文件**不要**再写 `load_dotenv()`。
- 依赖：`pyproject.toml` 增 `pymongo`（`uv add pymongo`）。

### 3.11 前端 `page/chat.html`（原生 HTML + CSS + JS）

**布局**：顶部标题 + 按钮（「新会话」「清空历史」）+ 状态提示；中部消息列表（user 右/assistant 左气泡）；底部输入框（textarea）+ 「发送」按钮。

**JS 逻辑**：

1. 页面加载：`sessionId = localStorage.getItem("parenting_session_id") || ("s_" + Date.now() + "_" + Math.random().toString(36).slice(2, 8))`；写入 `localStorage`。若有历史，`fetch("/history/" + encodeURIComponent(sessionId))` 渲染已有消息（assistant 附带来源卡片）。
2. 发送：`query = textarea.value.trim()`；为空不发送；禁用发送按钮；追加 user 气泡 + 空的 assistant 气泡（显示"正在思考…"）；`fetch("/query", {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({query, session_id: sessionId, is_stream:true})})`；成功后 `EventSource("/stream/" + encodeURIComponent(sessionId))`。
3. `EventSource` 监听：
   - `ready`：状态"已连接，正在检索…"；
   - `progress`：可显示 `data.done_list` 最后一个阶段（可选）；
   - `delta`：`const d = JSON.parse(e.data).delta || ""`；追加到 assistant 气泡文本（`textContent` 逐字追加，保留换行用 `white-space: pre-wrap`）；首次收到时移除"正在思考…"；
   - `final`：`const f = JSON.parse(e.data)`；用 `f.answer` 覆盖气泡文本；渲染来源卡片（`f.sources`：`article_title`、标签 `content_type`/`age_group`/`problem_type`、`scenario`、`source_file`）；`f.image_urls` 非空时在气泡下渲染缩略图/链接；若 `f.intent` 为 `high_risk` 或 `out_of_scope` 可显示提示徽标；关闭 EventSource；恢复发送按钮；
   - `error`：显示错误文本（`JSON.parse(e.data).error`）；关闭 EventSource；恢复发送按钮。
   - `onerror`：若尚未收到 final，提示"连接中断，请重试"并关闭。
4. 「新会话」：生成新 `sessionId` 写入 localStorage、清空消息区与输入框（不删旧历史）。
5. 「清空历史」：`fetch("/history/" + encodeURIComponent(sessionId), {method:"DELETE"})` → 清空消息区。
6. XSS：所有模型输出与来源字段用 `textContent` 插入，禁止 `innerHTML` 拼接用户/模型文本（来源卡片用 DOM 创建）。仅加载图片 URL 时校验以 `http://` 或 `https://` 开头。
7. Enter 发送，Shift+Enter 换行；样式与 `page/import.html` 同一套浅色风格（`--bg:#f5f7fb` 等）。

---

## 4. 数据结构

### 4.1 `QueryGraphState`（`processor/query_processor/state.py`，与数据对象设计 §8 一致）

| 字段 | 类型 | 默认值 | 说明 | 产出/消费节点 |
|---|---|---|---|---|
| `session_id` | `str` | `""` | 会话 ID | API 层 / 全节点 |
| `original_query` | `str` | `""` | 用户原始问题 | API 层 / confirm、answer |
| `rewritten_query` | `str` | `""` | 结合历史重写后的检索问题 | confirm → 检索节点 / rerank / answer |
| `intent` | `str` | `"parenting_qa"` | 意图枚举 | confirm → answer / API |
| `risk_type` | `str` | `""` | 高风险子类 | confirm → 历史 |
| `filters` | `dict` | `{"age_group": None, "problem_type": None, "content_type": None}` | 过滤条件 | confirm → 检索节点 / 历史 |
| `history` | `list[dict]` | `[]` | 最近 10 条历史（正序，读于 confirm，不含本轮） | confirm 写入 / answer 读取 |
| `is_stream` | `bool` | `False` | 是否 SSE | API 层 / 全节点 |
| `embedding_chunks` | `list[dict]` | `[]` | 普通混合检索 `ChunkHit` | node_search_embedding |
| `hyde_embedding_chunks` | `list[dict]` | `[]` | HyDE 检索 `ChunkHit` | node_search_embedding_hyde |
| `web_search_docs` | `list[dict]` | `[]` | 联网结果（固定 `[]`） | node_web_search_mcp |
| `rrf_chunks` | `list[dict]` | `[]` | RRF 融合结果 | node_rrf |
| `reranked_docs` | `list[dict]` | `[]` | 重排结果 | node_rerank |
| `prompt` | `str` | `""` | 生成用 prompt | node_answer_output |
| `answer` | `str` | `""` | 最终答案 / 固定兜底话术 | confirm / answer |
| `sources` | `list[dict]` | `[]` | 来源卡片 `SourceRef` | node_answer_output |
| `image_urls` | `list[str]` | `[]` | 答案引用图片链接 | node_answer_output |

- 必须提供：`QueryGraphState(TypedDict)`、`query_graph_default_state`、`create_query_default_state(**overrides)`（深拷贝默认字典再 update）、`get_query_default_state()`。
- `filters` 默认用不可变共享值没关系，但 `create_query_default_state` 是深拷贝，避免污染。

**字段读写矩阵**：

| 字段 | API 初始化 | confirm | search_embedding | hyde | web_mcp | rrf | rerank | answer_output |
|---|---|---|---|---|---|---|---|---|
| `session_id` | 写 | 读 | 读 | 读 | 读 | 读 | 读 | 读 |
| `original_query` | 写 | 读 | — | — | — | — | — | — |
| `rewritten_query` | — | 写 | 读 | 读 | 读 | — | 读 | 读 |
| `intent` / `risk_type` | 默认 | 写 | — | — | — | — | — | 读（历史/日志） |
| `filters` | 默认 | 写 | 读 | 读 | — | — | — | 读（历史） |
| `history` | 默认 | 写 | — | — | — | — | — | 读 |
| `embedding_chunks` | 默认 | — | 写 | — | — | 读 | — | — |
| `hyde_embedding_chunks` | 默认 | — | — | 写 | — | 读 | — | — |
| `web_search_docs` | 默认 | — | — | — | 写 | 读 | 读 | — |
| `rrf_chunks` | 默认 | — | — | — | — | 写 | 读 | — |
| `reranked_docs` | 默认 | — | — | — | — | — | 写 | 读 |
| `prompt` | 默认 | — | — | — | — | — | — | 写 |
| `answer` | 默认 | 可能写 | — | — | — | — | — | 读 / 写 |
| `sources` / `image_urls` | 默认 | — | — | — | — | — | — | 写 |

### 4.2 检索中间对象（与数据对象设计 §7 一致）

**`ChunkHit`**（`embedding_chunks[]` / `hyde_embedding_chunks[]` 元素）：

```json
{
  "chunk_id": "孩子发脾气时的家庭应对方法#0003",
  "content": "当孩子哭闹时，家长先蹲下来与孩子平视……",
  "title": "二、发脾气时的三步安抚法",
  "parent_title": "孩子发脾气时的家庭应对方法",
  "part": 1,
  "file_title": "孩子发脾气时的家庭应对方法",
  "article_title": "3-6岁孩子发脾气时，家长可以这样做",
  "author": "未知",
  "content_type": "育儿建议",
  "age_group": "3-6岁",
  "problem_type": "情绪管理",
  "scenario": "孩子一不顺心就哭闹打滚，家长不知如何安抚",
  "source_file": "孩子发脾气时的家庭应对方法.md",
  "source_path": "raw/d08351798ba74819/孩子发脾气时的家庭应对方法.md",
  "source_url": "",
  "score": 0.83,
  "retrieval_source": "hybrid"
}
```

**`rrf_chunks[]`**：在 `ChunkHit` 基础上 `score = __rrf_score__`、新增 `__rrf_score__`、`retrieval_sources`（如 `["hybrid","hyde"]`）。

**`reranked_docs[]`**：在 `rrf_chunks[]` 基础上新增 `text`（可能被精简后的文本）、`type="milvus"`、`__rerank_score__`；`score` 更新为重排分；保留 `__rrf_score__`。

**`SourceRef`**（`sources[]` 元素，10 个字段）：

```json
{
  "chunk_id": "孩子发脾气时的家庭应对方法#0003",
  "file_title": "孩子发脾气时的家庭应对方法",
  "article_title": "3-6岁孩子发脾气时，家长可以这样做",
  "author": "未知",
  "content_type": "育儿建议",
  "age_group": "3-6岁",
  "problem_type": "情绪管理",
  "scenario": "孩子一不顺心就哭闹打滚，家长不知如何安抚",
  "source_file": "孩子发脾气时的家庭应对方法.md",
  "source_path": "raw/d08351798ba74819/孩子发脾气时的家庭应对方法.md",
  "source_url": ""
}
```

### 4.3 MongoDB `parenting_kb.chat_history`（与数据对象设计 §10 一致）

```json
{
  "_id": "ObjectId",
  "session_id": "m2_test_001",
  "role": "assistant",
  "text": "当 3-6 岁孩子发脾气时……",
  "rewritten_query": "3-6岁孩子发脾气家长如何安抚引导",
  "intent": "parenting_qa",
  "filters": {"age_group": "3-6岁", "problem_type": "情绪管理", "content_type": null},
  "sources": [ /* SourceRef[] */ ],
  "image_urls": [],
  "ts": 1798459200.123
}
```

- user 消息：`intent=""`、`filters` 全 `null`、`sources=[]`、`image_urls=[]`、`rewritten_query` 为 confirm 改写结果。
- 索引：`[("session_id", 1), ("ts", -1)]`。
- 读取顺序：`get_recent_messages` 返回**时间正序**（旧到新）。

### 4.4 SSE 事件表（与数据对象设计 §13.2 一致，另含 `progress`）

| event | data | 发出方 |
|---|---|---|
| `ready` | `{}` | `sse_generator` 连接建立 |
| `progress` | `{"status": "...", "done_list": [...], "running_list": [...]}` | `task_utils._push_progress`（`progress` 为兼容事件，前端可忽略） |
| `delta` | `{"delta": "增量文本"}` | `node_answer_output`（LLM 流式；兜底/空结果时一次性推送全文） |
| `final` | `{"answer": "...", "status": "completed", "intent": "...", "sources": [...], "image_urls": [...]}` | `run_query_graph` 结束后推送 |
| `error` | `{"error": "..."}` | `run_query_graph` 异常 |

### 4.5 内存任务状态与节点中文名映射（`utils/task_utils.py`）

在 `_NODE_NAME_TO_CN` 追加：

| 节点名 | 中文名 |
|---|---|
| `node_query_confirm` | 确认查询意图 |
| `node_search_embedding` | 切片检索 |
| `node_search_embedding_hyde` | 切片检索(假设性回答) |
| `node_web_search_mcp` | 联网搜索 |
| `node_rrf` | 多路融合排序 |
| `node_rerank` | 重排序 |
| `node_answer_output` | 生成答案 |

### 4.6 Milvus 检索约定

- 检索集合：`milvus_config.chunks_collection`（`parenting_chunks`）。
- `output_fields` 固定常量 `CHUNK_OUTPUT_FIELDS = ("chunk_id","content","title","parent_title","part","file_title","article_title","author","content_type","age_group","problem_type","scenario","source_file","source_path","source_url")`（不含向量）。
- `create_hybrid_search_requests(dense_vector, sparse_vector, dense_params=None, sparse_params=None, expr=None, limit=10)`：
  - dense：`{"metric_type":"COSINE"}`、`anns_field="dense_vector"`；
  - sparse：`{"metric_type":"IP"}`、`anns_field="sparse_vector"`；
  - 两者都带同一个 `expr`。
- `hybrid_search(client, collection_name, reqs, ranker_weights=(0.5,0.5), norm_score=True, limit=10, output_fields=None)`：`WeightedRanker(w0, w1, norm_score=norm_score)`；异常记 error 返回 `None`。

---

## 5. 接口设计

### 5.1 页面与健康检查

| 方法 | URL | 响应 |
|---|---|---|
| GET | `/chat.html` | `page/chat.html`，`Content-Type: text/html; charset=utf-8` |
| GET | `/health` | `{"status": "ok"}` |

> 根路径 `/` 不注册（访问会 404，属正常）。

### 5.2 `POST /query`

**请求体**：

```json
{
  "query": "3-6岁孩子发脾气时家长可以怎么做？",
  "session_id": "s_20261228_001",
  "is_stream": true
}
```

```python
class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, description="用户问题")
    session_id: str | None = Field(None, description="会话ID，不传则新建")
    is_stream: bool = Field(True, description="是否SSE流式")
```

**响应（`is_stream=true`，立即返回）**：

```json
{"session_id": "s_20261228_001", "status": "processing"}
```

**响应（`is_stream=false`，等图跑完）**：

```json
{
  "session_id": "s_20261228_001",
  "answer": "【详细解释】……【方法建议】……【沟通话术】……【注意事项】……【参考来源】……",
  "intent": "parenting_qa",
  "sources": [ /* SourceRef[] */ ],
  "image_urls": [],
  "status": "completed"
}
```

**错误**：

| 场景 | 状态码 | 响应 |
|---|---|---|
| `query` 缺失/空串/纯空白 | 400（空串由路由校验）/ 422（Pydantic 校验失败） | `{"error": "query 不能为空"}` |
| 图执行失败（非流式） | 500 | `{"error": "..."}` |
| 流式图执行失败 | SSE 连接保持，推 `error` 事件 | `event: error` + `{"error": "..."}` |

### 5.3 `GET /stream/{session_id}`

- 队列不存在（未调用 `/query`、会话已结束、服务重启）→ 404 `{"error": "会话不存在或已结束"}`。
- 存在 → `StreamingResponse`，`media_type="text/event-stream"`，帧格式见 §2.4 / §4.4。
- 建议附带响应头 `Cache-Control: no-cache`、`X-Accel-Buffering: no`（可选）。

### 5.4 历史接口

**`GET /history/{session_id}`**

```json
{
  "session_id": "m2_test_001",
  "messages": [
    {"role": "user", "text": "3-6岁孩子发脾气怎么办？", "intent": "", "sources": [], "image_urls": [], "ts": 1798459190.0},
    {"role": "assistant", "text": "【详细解释】……", "intent": "parenting_qa", "sources": [ /* SourceRef[] */ ], "image_urls": [], "ts": 1798459200.1}
  ]
}
```

- 无记录：200 + `{"session_id": "...", "messages": []}`。
- 顺序：`ts` 正序（旧 → 新）。

**`DELETE /history/{session_id}`**

```json
{"session_id": "m2_test_001", "deleted_count": 2}
```

### 5.5 环境变量（沿用 `.env` 现有键，无新增必填键）

| 键 | 使用位置 | 说明 |
|---|---|---|
| `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `LLM_DEFAULT_MODEL` / `LLM_DEFAULT_TEMPERATURE` | `lm_config` → `lm_utils` | 意图识别、HyDE、精简、生成答案 |
| `MILVUS_URL` / `CHUNKS_COLLECTION` | `milvus_config` | 混合检索 |
| `MONGO_URL` / `MONGO_DB_NAME` | 新增 `mongo_config` | 历史库；集合名固定常量 `chat_history` |
| `BGE_M3_PATH` / `BGE_M3` / `BGE_DEVICE` / `BGE_FP16` | `embedding_config` | 问题向量化 |
| `BGE_RERANKER_LARGE` / `BGE_RERANKER_DEVICE` / `BGE_RERANKER_FP16` | 新增 `reranker_config` | 重排模型 |
| `WEB_SEARCH_ENABLED` | 新增 `query_config` | 默认 `false`；MVP 无论真假都返回 `[]`（仅日志区分） |
| `LOG_CONSOLE_*` / `LOG_FILE_*` | `logger` | 已有 |

- `.env.example` 已包含 `MONGO_URL`/`MONGO_DB_NAME`/`BGE_RERANKER_*`/`WEB_SEARCH_ENABLED`，**无需新增键**；如实现期新增了任何键，必须同步 `.env`、`.env.example`、`dev-conventions` §4。
- 依赖：`uv add pymongo`（`pyproject.toml` 增 `pymongo>=4.10`；`bson` 随 `pymongo` 自带）。`langchain-core`（`HumanMessage`/`JsonOutputParser`/`StrOutputParser`）已随 `langchain` 安装。`FlagEmbedding.FlagReranker` 已随 `flagembedding` 安装。

### 5.6 函数级接口（模块内，见 §7 详表）

- `run_query_graph(session_id, user_query, is_stream) -> dict | None`
- `node_query_confirm(state) -> QueryGraphState`
- `node_search_embedding(state) -> QueryGraphState`
- `node_search_embedding_hyde(state) -> QueryGraphState`
- `node_web_search_mcp(state) -> QueryGraphState`
- `node_rrf(state) -> QueryGraphState`
- `node_rerank(state) -> QueryGraphState`
- `node_answer_output(state) -> QueryGraphState`

---

## 6. 程序文件清单

### 6.1 公共层新增/修改

| # | 文件 | 操作 | 职责 |
|---|---|---|---|
| 1 | `common/config/mongo_config.py` | 新增 | `MongoConfig(mongo_url, db_name)`，读 `MONGO_URL`/`MONGO_DB_NAME`（默认 `parenting_kb`） |
| 2 | `common/config/reranker_config.py` | 新增 | `RerankerConfig(bge_reranker_large, device, fp16)`，读 `BGE_RERANKER_LARGE`/`BGE_RERANKER_DEVICE`/`BGE_RERANKER_FP16`（`_env_bool` 同 `embedding_config.py`） |
| 3 | `common/config/query_config.py` | 新增 | `QueryConfig(web_search_enabled: bool)`，读 `WEB_SEARCH_ENABLED`（默认 `False`） |
| 4 | `common/constants/query_constants.py` | 新增 | 检索/重排常量：`RETRIEVAL_TOP_K=10`、`HYBRID_WEIGHTS=(0.5,0.5)`、`CHUNK_OUTPUT_FIELDS`（§4.6 元组）、`RRF_K=60`、`RRF_LIMIT=10`、`RRF_WEIGHTS_HYBRID_HYDE=(0.5,0.5)`、`RRF_WEIGHTS_WITH_WEB=(0.45,0.45,0.10)`、`RERANK_MAX_TOPK=10`、`RERANK_MIN_TOPK=1`、`RERANK_GAP_ABS=0.5`、`RERANK_GAP_RATIO=0.25`、`RERANK_MAX_INPUT_TOKENS=512`、`RERANK_SUMMARY_CHAR_RATIO=1.3`、`RERANK_MIN_SUMMARY_CHARS=50`、`RERANK_FALLBACK_TOPK=5`、`HISTORY_LIMIT=10`、`HISTORY_API_LIMIT=50`、`MAX_SOURCES=5`、`INTENTS=("parenting_qa","out_of_scope","high_risk")`、`RISK_TYPES=(...)` |
| 5 | `utils/sse_utils.py` | 新增 | `SSEEvent`、`create_sse_queue`、`get_sse_queue`、`remove_sse_queue`、`push_to_session`、`sse_generator`；**去掉旧版所有 `print`，改用 `logger`** |
| 6 | `utils/clients/mongo_history_utils.py` | 新增 | 单例 `HistoryMongoTool`、`get_history_mongo_tool`、`save_chat_message`、`get_recent_messages`（正序）、`clear_history`、`update_message_sources`；集合 `chat_history`（§3.10） |
| 7 | `utils/lm/reranker_utils.py` | 新增 | `get_reranker_model()` 懒加载 `FlagReranker` 单例；`compute_token_number(content) -> int`（§3.7） |
| 8 | `utils/clients/milvus_utils.py` | 修改 | 保留 `get_milvus_client`；追加 `create_hybrid_search_requests`、`hybrid_search`、`build_filter_expr`（§3.9、§4.6） |
| 9 | `utils/task_utils.py` | 修改 | `_NODE_NAME_TO_CN` 增加 M2 7 个节点映射（§4.5） |

### 6.2 提示词模板（`common/prompt/`，文案见附录 A）

| # | 文件 | 占位符 | 使用方 |
|---|---|---|---|
| 10 | `query_confirm.prompt` | `{history_text}`、`{query}` | `node_query_confirm`（JSON 输出，字面大括号**双写**） |
| 11 | `answer_out.prompt` | `{context}`、`{history}`、`{question}` | `node_answer_output` |
| 12 | `hyde_prompt.prompt` | `{rewritten_query}` | `node_search_embedding_hyde` |
| 13 | `rerank_text_refine.prompt` | `{question}`、`{answer}`、`{limit}` | `node_rerank` |
| 14 | `safety_fallback.prompt` | 无（固定文案） | `node_query_confirm`（`load_prompt("safety_fallback")` 不传 kwargs） |
| 15 | `out_of_scope_fallback.prompt` | 无（固定文案） | `node_query_confirm` |
| 16 | `no_result_fallback.prompt` | 无（固定文案） | `node_answer_output`（空检索结果） |

### 6.3 检索模块（`processor/query_processor/`，全部新增）

| # | 文件 | 职责 |
|---|---|---|
| 17 | `processor/query_processor/__init__.py` | 包标记（空） |
| 18 | `processor/query_processor/state.py` | `QueryGraphState`、默认字典、`create_query_default_state`、`get_query_default_state`（§4.1） |
| 19 | `processor/query_processor/main_graph.py` | `StateGraph` 组装 + `route_after_confirm` + `query_app`（§2.2） |
| 20 | `processor/query_processor/nodes/__init__.py` | 包标记（空） |
| 21 | `processor/query_processor/nodes/node_query_confirm.py` | 意图/风险/过滤/重写 + 固定话术短路 + 写 user 历史（§3.2） |
| 22 | `processor/query_processor/nodes/node_search_embedding.py` | 混合检索 + 标量过滤（§3.3） |
| 23 | `processor/query_processor/nodes/node_search_embedding_hyde.py` | HyDE 检索（§3.4） |
| 24 | `processor/query_processor/nodes/node_web_search_mcp.py` | MVP 占位，固定返回 `[]`（§3.5） |
| 25 | `processor/query_processor/nodes/node_rrf.py` | 加权 RRF 融合去重（§3.6） |
| 26 | `processor/query_processor/nodes/node_rerank.py` | 超长精简 + Cross-Encoder 打分 + 断崖动态 TopK（§3.7） |
| 27 | `processor/query_processor/nodes/node_answer_output.py` | 固定兜底短路 / 空结果兜底 / prompt 组装 / LLM 流式 / sources / image_urls / 写 assistant 历史（§3.8） |

### 6.4 接口与页面

| # | 文件 | 操作 | 职责 |
|---|---|---|---|
| 28 | `api/query_service.py` | 新增 | 8001 检索服务：`/query`、`/stream/{session_id}`、`/history/{session_id}`（GET/DELETE）、`/chat.html`、`/health`；顶部 `sys.path` 头部；`run_query_graph`（§3.1） |
| 29 | `page/chat.html` | 新增 | 原生 HTML 聊天页（§3.11） |
| 30 | `pyproject.toml` | 修改 | `uv add pymongo`（`pymongo>=4.10`）；不新增其他依赖 |

> 文件总数：新增 28 个（含 7 个 prompt、1 个 html、19 个 py/`__init__`）+ 修改 3 个（`milvus_utils.py`、`task_utils.py`、`pyproject.toml`，外加 `.env.example` 若实现期有新增键）。
> **不要改动**：`processor/import_processor/`、`api/file_import_service.py`、`page/import.html`、`common/prompt/{image_summary,metadata_extract}.prompt`、M1 的 `state.py`/`main_graph.py`/节点。

---

## 7. 函数说明

### 7.1 `api/query_service.py`

| 函数 | 入参 | 出参 | 异常 / 备注 |
|---|---|---|---|
| `chat_html()` | — | `FileResponse` | 文件缺失 → 500 |
| `health_check()` | — | `{"status": "ok"}` | — |
| `query(query_request: QueryRequest, background_tasks: BackgroundTasks)` | `QueryRequest` | 流式 `{"session_id","status"}`；非流式 `QueryResponse` dict | `query` 空 → 400 `{"error":"query 不能为空"}`；非流式图异常 → 500 `{"error": ...}` |
| `run_query_graph(session_id, user_query, is_stream)` | 3 个参数 | `dict | None`（流式失败返回 None，非流式失败重抛） | 内部 `try/except`；日志含 session_id |
| `stream(session_id, request: Request)` | 路径参数、`Request` | `StreamingResponse` 或 404 JSON | 队列不存在 → 404 `{"error":"会话不存在或已结束"}` |
| `get_history(session_id)` | 路径参数 | `{"session_id","messages":[...]}` | 内部异常记 error，返回空 messages（或 500，二选一：建议记 error 返回空） |
| `delete_history(session_id)` | 路径参数 | `{"session_id","deleted_count": int}` | — |

### 7.2 `utils/sse_utils.py`

| 函数 | 入参 | 出参 | 备注 |
|---|---|---|---|
| `create_sse_queue(session_id)` | `str` | `queue.Queue` | 每次新建并**替换** `_session_stream[session_id]`；加锁（`threading.Lock`）避免并发读写 |
| `get_sse_queue(session_id)` | `str` | `Queue | None` | — |
| `remove_sse_queue(session_id)` | `str` | `None` | `pop(session_id, None)` |
| `push_to_session(session_id, event, data)` | `str, str, dict` | `None` | 无队列 → `logger.debug`（不是 print）；有 → `queue.put({"event": event, "data": data})` |
| `sse_generator(session_id, request)` | `str, Request` | `AsyncGenerator[str, None]` | 先 `yield _sse_pack("ready", {})`；循环 `loop.run_in_executor(None, queue.get, True, 1.0)`，`queue.Empty` 继续；`__close__` 退出；`request.is_disconnected()` 退出；`finally: remove_sse_queue`；不抛异常给上层（捕获 `CancelledError/ConnectionResetError/BrokenPipeError` 静默返回） |

### 7.3 `utils/clients/milvus_utils.py`（追加函数）

| 函数 | 入参 | 出参 | 异常 / 备注 |
|---|---|---|---|
| `create_hybrid_search_requests(dense_vector, sparse_vector, dense_params=None, sparse_params=None, expr=None, limit=10)` | 向量与过滤式 | `[AnnSearchRequest, AnnSearchRequest]` | dense `COSINE`、sparse `IP`；默认参数勿写可变默认值（用 `if None` 赋值） |
| `hybrid_search(client, collection_name, reqs, ranker_weights=(0.5,0.5), norm_score=True, limit=10, output_fields=None)` | 客户端/请求 | `list`（`res[0]` 为命中列表）或 `None` | 异常 `logger.error(..., exc_info=True)` 返回 `None`；`output_fields` 默认 `list(CHUNK_OUTPUT_FIELDS)` |
| `build_filter_expr(filters: dict | None) -> str | None` | 过滤字典 | 表达式字符串或 `None` | 见 §3.9；用 `expand_filter_value`、`escape_milvus_string` |

### 7.4 `utils/clients/mongo_history_utils.py`

| 函数 | 入参 | 出参 | 异常 / 备注 |
|---|---|---|---|
| `get_history_mongo_tool()` | — | `HistoryMongoTool` | 懒加载单例；连接失败抛异常（由调用方或模块级捕获记 warning） |
| `save_chat_message(session_id, role, text, rewritten_query="", intent="", filters=None, sources=None, image_urls=None, message_id=None)` | 字段 | `str`（ObjectId 字符串） | `filters` 缺省补三键全 None；`sources`/`image_urls` 缺省 `[]` |
| `get_recent_messages(session_id, limit=10)` | `str, int` | `list[dict]`（**正序**） | 异常记 error 返回 `[]` |
| `clear_history(session_id)` | `str` | `int` | 异常记 error 返回 `0` |
| `update_message_sources(ids, sources)` | `list[str], list[dict]` | `int` | 预留，M2 不调用 |

### 7.5 `utils/lm/reranker_utils.py`

| 函数 | 入参 | 出参 | 备注 |
|---|---|---|---|
| `get_reranker_model()` | — | `FlagReranker` | 懒加载单例；`model_name_or_path=reranker_config.bge_reranker_large, device=..., use_fp16=...`；路径/加载失败抛异常（`node_rerank` 捕获降级） |
| `compute_token_number(content)` | `str` | `int` | `reranker.tokenizer.encode(content, add_special_tokens=False)` 长度 |

### 7.6 `processor/query_processor/state.py`

`QueryGraphState(TypedDict)`、`query_graph_default_state`、`create_query_default_state(**overrides)`、`get_query_default_state()`；字段见 §4.1。

### 7.7 节点文件函数清单

**`node_query_confirm.py`**

| 函数 | 入参 | 出参 | 备注 |
|---|---|---|---|
| `validate_and_get_data(state)` | state | `(session_id, original_query)` | 空 → `ValueError` |
| `get_history_by_session_id(session_id)` | `str` | `list[dict]` | `get_recent_messages(session_id, limit=HISTORY_LIMIT)` |
| `format_history_text(records)` | `list[dict]` | `str` | 无记录 → `"没有历史对话记录"` |
| `call_llm_confirm(history_text, original_query)` | `str, str` | `dict` | `get_llm_client(json_mode=True)` + `JsonOutputParser`；网络/解析异常抛出给上层重试 |
| `parse_confirm_result(res_dict, original_query)` | `dict, str` | `dict`（`intent/risk_type/rewritten_query/filters`） | 规范化规则见 §3.2 第 5 步 |
| `save_user_chat_message(state)` | state | `None` | 捕获异常只记 error |
| `node_query_confirm(state)` | state | state | `@node_log` + 7 步 TODO |

**`node_search_embedding.py`**

| 函数 | 入参 | 出参 | 备注 |
|---|---|---|---|
| `validate_and_get_data(state)` | state | `(rewritten_query, filters)` | `rewritten_query` 空 → `ValueError` |
| `select_chunks_in_milvus(rewritten_query, filters)` | `str, dict` | `list[dict]`（扁平化 ChunkHit） | 见 §3.3；hybrid_search 返回 None → `[]` |
| `node_search_embedding(state)` | state | state | `@node_log` + 7 步 TODO |

**`node_search_embedding_hyde.py`**

| 函数 | 入参 | 出参 | 备注 |
|---|---|---|---|
| `validate_and_get_data(state)` | state | `(rewritten_query, filters)` | 同上 |
| `call_llm_hyde(rewritten_query)` | `str` | `str | None` | 异常返回 `None` |
| `select_chunks_in_milvus(rewritten_query, hyde_answer, filters)` | 3 个参数 | `list[dict]` | 嵌入文本 `"问题:"+q+"\n假设性回答:"+a` |
| `node_search_embedding_hyde(state)` | state | state | `hyde_answer is None` → `hyde_embedding_chunks=[]` 正常返回 |

**`node_web_search_mcp.py`**

| 函数 | 入参 | 出参 | 备注 |
|---|---|---|---|
| `validate_and_get_data(state)` | state | `rewritten_query` | 空 → `ValueError` |
| `node_web_search_mcp(state)` | state | state | 固定 `web_search_docs=[]`；不 import MCP 相关库 |

**`node_rrf.py`**

| 函数 | 入参 | 出参 | 备注 |
|---|---|---|---|
| `validate_and_get_data(state)` | state | `(embedding_chunks, hyde_chunks, web_docs)` | 不 raise；全空由节点处理 |
| `use_rrf_rank(data_list, k=RRF_K, limit=RRF_LIMIT)` | `list[tuple[float, list]]` | `list[dict]` | 见 §3.6；`sources_map` 记录 `retrieval_source` |
| `node_rrf(state)` | state | state | 全空 → `rrf_chunks=[]`，不抛错 |

**`node_rerank.py`**

| 函数 | 入参 | 出参 | 备注 |
|---|---|---|---|
| `validate_and_get_data(state)` | state | `(rrf_chunks, web_docs, rewritten_query)` | `rewritten_query` 空 → `ValueError` |
| `merge_items(rrf_chunks, web_docs)` | 两路 | `list[dict]` | 对齐结构（`text/title/type/url`，保留原字段） |
| `create_question_answer_pair(items, rewritten_query)` | 列表、问题 | `list[list[str]]` | 超长走 `rerank_text_refine` 压缩；压缩失败截断 |
| `score_and_sort(items, pairs)` | 列表、问答对 | `None`（原地改 `score/__rerank_score__` 并排序） | `compute_score(pairs, normalize=True)`；标量结果包成列表 |
| `dynamic_topk(items)` | 已排序列表 | `list[dict]` | 断崖规则；`cur<=0` 时 ratio=0 |
| `node_rerank(state)` | state | state | 空 → `[]`；reranker 异常 → 降级 `merged_list[:5]` |

**`node_answer_output.py`**

| 函数 | 入参 | 出参 | 备注 |
|---|---|---|---|
| `validate_and_get_data(state)` | state | `(session_id, rewritten_query, reranked_docs)` | 前两者空 → `ValueError`；`reranked_docs` 可为空（空走兜底） |
| `format_history_text(records)` | `list[dict]` | `str` | 与 confirm 同规则（可各自实现，避免跨节点 import） |
| `build_context(reranked_docs)` | `list[dict]` | `str` | 每条形如 §3.8 第 4 步 |
| `build_sources(reranked_docs)` | `list[dict]` | `list[SourceRef]` | 按 `chunk_id` 去重、最多 5 条、保持顺序 |
| `extract_image_urls(reranked_docs)` | `list[dict]` | `list[str]` | 正则 + 扩展名判断，去重 |
| `call_llm_create_answer(prompt_text, is_stream, session_id)` | `str, bool, str` | `str` | 流式逐 chunk `push_to_session(session_id, SSEEvent.DELTA, {"delta": ...})`；非流式 `invoke([HumanMessage(...)])` |
| `save_assistant_message(state)` | state | `None` | 捕获异常只记 error |
| `node_answer_output(state)` | state | state | 分支 A / B1 / B2 见 §3.8 |

### 7.8 `page/chat.html` 的 JS 函数

| 函数 | 作用 |
|---|---|
| `getOrCreateSessionId()` | 读写 `localStorage["parenting_session_id"]` |
| `appendMessage(role, text, meta)` | 追加气泡（`textContent`） |
| `renderSources(container, sources)` | 渲染来源卡片（DOM 创建，不用 innerHTML 拼数据） |
| `loadHistory()` | 启动时 `GET /history/{sessionId}` 回填 |
| `sendQuery()` | 校验、追加气泡、`POST /query`、`connectStream()` |
| `connectStream()` | `EventSource("/stream/{sessionId}")`，绑定 `ready/progress/delta/final/error/onerror` |
| `newSession()` | 重置 sessionId 与消息区 |
| `clearHistory()` | `DELETE /history/{sessionId}` 后清空消息区 |

---

## 8. 伪代码

### 8.1 `run_query_graph`

```text
def run_query_graph(session_id, user_query, is_stream):
    try:
        clear_task(session_id)
        update_task_status(session_id, PROCESSING, is_stream)
        init_state = create_query_default_state(
            session_id=session_id, is_stream=is_stream, original_query=user_query
        )
        final_state = query_app.invoke(init_state)
        update_task_status(session_id, COMPLETED, is_stream)
        if is_stream:
            push_to_session(session_id, SSEEvent.FINAL, {
                "answer": final_state.get("answer", ""),
                "status": "completed",
                "intent": final_state.get("intent", ""),
                "sources": final_state.get("sources", []),
                "image_urls": final_state.get("image_urls", []),
            })
        return final_state
    except Exception as e:
        update_task_status(session_id, FAILED, is_stream)
        logger.error(f"[{session_id}] 检索图执行失败：{e}", exc_info=True)
        if is_stream:
            push_to_session(session_id, SSEEvent.ERROR, {"error": str(e)})
            return None
        raise
```

### 8.2 `node_query_confirm`

```text
node:
    add_running_task(session_id, "node_query_confirm", is_stream)
    session_id, original_query = validate_and_get_data(state)
    records = get_history_by_session_id(session_id)          # 最近 10 条，正序
    history_text = format_history_text(records)

    result = None
    for attempt in (1, 2):
        try:
            raw = call_llm_confirm(history_text, original_query)
            result = parse_confirm_result(raw, original_query)
            break
        except Exception as e:
            logger.error(f"query_confirm LLM 第 {attempt} 次失败：{e}", exc_info=True)
    if result is None:
        result = {"intent": "parenting_qa", "risk_type": "",
                  "rewritten_query": original_query,
                  "filters": {"age_group": None, "problem_type": None, "content_type": None}}

    state["history"] = records
    state["intent"] = result["intent"]
    state["risk_type"] = result["risk_type"]
    state["rewritten_query"] = result["rewritten_query"]
    state["filters"] = result["filters"]

    if result["intent"] == "high_risk":
        state["answer"] = load_prompt("safety_fallback")
        state["rewritten_query"] = ""
        state["filters"] = {"age_group": None, "problem_type": None, "content_type": None}
    elif result["intent"] == "out_of_scope":
        state["answer"] = load_prompt("out_of_scope_fallback")
        state["rewritten_query"] = ""
        state["filters"] = {"age_group": None, "problem_type": None, "content_type": None}
    else:
        state.setdefault("answer", "")

    try:
        save_chat_message(session_id=session_id, role="user",
                          text=original_query,
                          rewritten_query=state.get("rewritten_query", ""),
                          intent="", filters=None, sources=[], image_urls=[])
    except Exception as e:
        logger.error(f"保存 user 历史失败：{e}", exc_info=True)

    add_done_task(session_id, "node_query_confirm", is_stream)
    return state
```

### 8.3 `build_filter_expr`

```text
def build_filter_expr(filters):
    if not isinstance(filters, dict):
        return None
    parts = []
    for field in ("age_group", "problem_type"):
        v = filters.get(field)
        if isinstance(v, str) and v.strip():
            values = expand_filter_value(v.strip())
            if len(values) == 1:
                parts.append(f'{field} == "{escape_milvus_string(values[0])}"')
            else:
                joined = ", ".join(f'"{escape_milvus_string(x)}"' for x in values)
                parts.append(f"{field} in [{joined}]")
    ct = filters.get("content_type")
    if isinstance(ct, str) and ct.strip():
        parts.append(f'content_type == "{escape_milvus_string(ct.strip())}"')
    return " and ".join(parts) if parts else None
```

### 8.4 混合检索（embedding 与 HyDE 共用形态）

```text
def select_chunks_in_milvus(rewritten_query, filters, retrieval_source, extra_text=""):
    text_to_embed = f"问题:{rewritten_query}\n假设性回答:{extra_text}" if extra_text else rewritten_query
    emb = generate_embeddings([text_to_embed])
    dense, sparse = emb["dense"][0], emb["sparse"][0]
    expr = build_filter_expr(filters)
    reqs = create_hybrid_search_requests(
        dense_vector=dense, sparse_vector=sparse, expr=expr, limit=RETRIEVAL_TOP_K)
    resp = hybrid_search(
        client=get_milvus_client(),
        collection_name=milvus_config.chunks_collection,
        reqs=reqs, ranker_weights=(0.5, 0.5), norm_score=True,
        limit=RETRIEVAL_TOP_K, output_fields=list(CHUNK_OUTPUT_FIELDS))
    if not resp or not resp[0]:
        return []
    hits = []
    for item in resp[0]:
        entity = dict(item.get("entity") or {})
        chunk_id = entity.get("chunk_id") or str(item.get("id", ""))
        if not chunk_id:
            continue
        entity["chunk_id"] = chunk_id
        entity["score"] = float(item.get("distance", 0.0))
        entity["retrieval_source"] = retrieval_source
        if "part" in entity:
            entity["part"] = int(entity["part"])
        hits.append(entity)
    return hits
```

### 8.5 `node_rrf`

```text
def use_rrf_rank(data_list, k=60, limit=10):
    score_dict, chunk_dict, sources_map = {}, {}, {}
    for weight, chunks in data_list:
        for rank, chunk in enumerate(chunks, start=1):
            cid = chunk.get("chunk_id")
            if not cid:
                continue
            score_dict[cid] = score_dict.get(cid, 0.0) + weight * (1.0 / (k + rank))
            if cid not in chunk_dict:
                chunk_dict[cid] = chunk
            src = chunk.get("retrieval_source") or chunk.get("type") or ""
            if src:
                sources_map.setdefault(cid, [])
                if src not in sources_map[cid]:
                    sources_map[cid].append(src)
    out = []
    for cid, chunk in chunk_dict.items():
        item = dict(chunk)
        item["score"] = score_dict[cid]
        item["__rrf_score__"] = score_dict[cid]
        item["retrieval_sources"] = sources_map.get(cid, [])
        out.append(item)
    out.sort(key=lambda x: x["__rrf_score__"], reverse=True)
    return out[:limit]

node:
    add_running_task(...)
    emb, hyde, web = validate_and_get_data(state)
    if not (emb or hyde or web):
        state["rrf_chunks"] = []
        add_done_task(...)
        return state
    if web:
        data_list = [(w, c) for w, c in ((0.45, emb), (0.45, hyde), (0.10, web)) if c]
    else:
        available = [c for c in (emb, hyde) if c]
        w = 1.0 / len(available)
        data_list = [(w, c) for c in available]
    state["rrf_chunks"] = use_rrf_rank(data_list)
    add_done_task(...)
    return state
```

### 8.6 `node_rerank` 的 `dynamic_topk`

```text
def dynamic_topk(items):
    max_topk = min(RERANK_MAX_TOPK, len(items))
    topk = max_topk
    if max_topk > RERANK_MIN_TOPK:
        for i in range(RERANK_MIN_TOPK - 1, max_topk - 1):
            cur = items[i].get("__rerank_score__", 0.0)
            nxt = items[i+1].get("__rerank_score__", 0.0)
            gap = cur - nxt
            ratio = gap / cur if cur > 0 else 0.0
            if gap > RERANK_GAP_ABS or ratio > RERANK_GAP_RATIO:
                topk = i + 1
                break
    return items[:topk]
```

### 8.7 `node_answer_output`

```text
node:
    add_running_task(session_id, "node_answer_output", is_stream)

    if state.get("answer"):                       # 分支 A：固定兜底短路
        if is_stream:
            push_to_session(session_id, SSEEvent.DELTA, {"delta": state["answer"]})
        state["sources"] = []
        state["image_urls"] = []
        save_assistant_message(state)
        add_done_task(...)
        return state

    session_id, rewritten_query, reranked_docs = validate_and_get_data(state)

    if not reranked_docs:                         # 分支 B1：空结果兜底
        state["answer"] = load_prompt("no_result_fallback")
        state["sources"] = []
        state["image_urls"] = []
        state["prompt"] = ""
        if is_stream:
            push_to_session(session_id, SSEEvent.DELTA, {"delta": state["answer"]})
        save_assistant_message(state)
        add_done_task(...)
        return state

    history_text = format_history_text(state.get("history") or [])   # B2 正常生成
    context = build_context(reranked_docs)
    prompt_text = load_prompt("answer_out", context=context, history=history_text, question=rewritten_query)
    state["prompt"] = prompt_text
    answer = call_llm_create_answer(prompt_text, is_stream, session_id)
    state["answer"] = answer
    state["sources"] = build_sources(reranked_docs)
    state["image_urls"] = extract_image_urls(reranked_docs)
    save_assistant_message(state)
    add_done_task(...)
    return state
```

### 8.8 `save_assistant_message`

```text
def save_assistant_message(state):
    try:
        save_chat_message(
            session_id=state["session_id"],
            role="assistant",
            text=state.get("answer", ""),
            rewritten_query=state.get("rewritten_query", ""),
            intent=state.get("intent", "parenting_qa"),
            filters=state.get("filters"),
            sources=state.get("sources", []),
            image_urls=state.get("image_urls", []),
        )
    except Exception as e:
        logger.error(f"[{state.get('session_id')}] 保存 assistant 历史失败：{e}", exc_info=True)
```

---

## 9. 验收用例

**前置条件（全部用例共用）**：

1. 依赖：`uv sync` 后 `pymongo` 已安装（`uv add pymongo`）；BGE-M3、bge-reranker-large 本地权重已就位（`.env` 中 `BGE_M3_PATH`、`BGE_RERANKER_LARGE` 有效）。
2. 外部服务：虚拟机已开机，Milvus（19530）、MongoDB（27017）可用；`parenting_chunks`/`parenting_docs` 已有 M1 导入的数据（至少 `孩子发脾气时的家庭应对方法` 9 条 chunk）；`parenting_kb.chat_history` 可写。
3. 启动服务（项目根目录，8001 端口）：
   ```powershell
   uv run .venv/Scripts/python.exe api/query_service.py
   ```
   预期日志：`Uvicorn running on http://127.0.0.1:8001`；首次检索/重排会加载 BGE-M3 与 reranker（CPU，较慢，耐心等）。
4. 清空测试会话（可选）：`python -c "from utils.clients.mongo_history_utils import clear_history; print(clear_history('m2_test_001'))"`。
5. Windows 下中文请求体/标题一律用 Python `requests`（`json=` 自动 UTF-8），不要用 `curl` 传中文文件名/中文体；SSE 可用 `curl -N`（只含 ASCII session_id）。

**用例 1（正常/非流式）：育儿问题走完 7 节点并返回结构化答案**

- 前置：服务已启动；M1 数据在库；Mongo 可写。
- 操作（项目根目录）：
  ```powershell
  uv run .venv/Scripts/python.exe -c "import requests, json; r=requests.post('http://127.0.0.1:8001/query', json={'query':'3-6岁孩子发脾气时家长可以怎么做？','session_id':'m2_test_001','is_stream':False}, timeout=300); print(r.status_code); d=r.json(); print(json.dumps({k:d.get(k) for k in ['intent']}, ensure_ascii=False)); print('answer_len:', len(d.get('answer',''))); print('sources:', len(d.get('sources',[]))); print(d.get('answer','')[:120]); print(d.get('sources',[])[0] if d.get('sources') else None)"
  ```
- 期望：HTTP 200；`intent == "parenting_qa"`；`answer` 含【详细解释】【方法建议】【沟通话术】【注意事项】【参考来源】五个小标题；`sources` ≥ 1，首条含 `chunk_id`（形如 `孩子发脾气时的家庭应对方法#xxxx`）、`article_title`、`content_type`、`age_group`、`problem_type`、`scenario`、`source_path`；`image_urls` 为列表。
- 验证：日志出现 `node_query_confirm` → `node_search_embedding` / `node_search_embedding_hyde` / `node_web_search_mcp` → `node_rrf` → `node_rerank` → `node_answer_output` 顺序的完成记录（并行三路先后不定）；Mongo `chat_history` 该 session 有 2 条（user + assistant），assistant 的 `intent="parenting_qa"`、`sources` 非空；用 `python -c` 查 Mongo 输出。

**用例 2（正常/流式 SSE）：ready → delta → final 完整**

- 操作：分两步。① 发流式请求：
  ```powershell
  uv run .venv/Scripts/python.exe -c "import requests; r=requests.post('http://127.0.0.1:8001/query', json={'query':'宝宝发脾气家长怎么安抚？','session_id':'m2_test_sse','is_stream':True}, timeout=30); print(r.status_code, r.json())"
  ```
  预期立即输出 `200 {'session_id': 'm2_test_sse', 'status': 'processing'}`。② 订阅 SSE（新建临时脚本 `test_m2_sse.py`，验收后删除；或直接用 `curl -N http://127.0.0.1:8001/stream/m2_test_sse` 观察）：
  ```python
  import json
  import requests

  sid = "m2_test_sse"
  ev = None
  counts = {}
  final = None
  with requests.get(f"http://127.0.0.1:8001/stream/{sid}", stream=True, timeout=300) as resp:
      for line in resp.iter_lines(decode_unicode=True):
          if not line:
              continue
          if line.startswith("event:"):
              ev = line.split(":", 1)[1].strip()
          elif line.startswith("data:"):
              counts[ev] = counts.get(ev, 0) + 1
              if ev == "final":
                  final = json.loads(line.split(":", 1)[1])
                  break
  print("events:", counts)
  print("final keys:", list(final.keys()) if final else None)
  print("final answer_len:", len(final.get("answer", "")) if final else 0)
  print("final intent:", final.get("intent") if final else None)
  print("final sources:", len(final.get("sources", [])) if final else 0)
  ```
- 期望：SSE 收到 ≥1 个 `ready`、≥2 个 `delta`、1 个 `final`；`final` 含 `answer/status/intent/sources/image_urls`；`final.answer` 与所有 `delta` 拼接一致（允许末尾空白差异）；`status=="completed"`。
- 注意：需等 SSE 推完再关连接；`GET /stream` 必须在 `POST /query` **之后**调用（队列由 POST 创建），否则 404。

**用例 3（正常/多轮 + 历史接口）**

- 操作：同一 `session_id="m2_test_001"` 再发：`POST /query {"query":"那 6-12 岁的孩子呢？","session_id":"m2_test_001","is_stream":false}`；然后 `GET /history/m2_test_001`；再 `GET /history/m2_not_exist`。
- 期望：第二问 `intent=="parenting_qa"`，日志/历史中 `rewritten_query` 结合了上文（含"6-12岁"或"发脾气/情绪"等关键词），`answer` 非空；`GET /history/m2_test_001` 返回 4 条 `messages`，按 `ts` 正序（user, assistant, user, assistant），user 的 `intent==""`、`sources==[]`，assistant 的 `intent=="parenting_qa"`、含 `sources`；`GET /history/m2_not_exist` 返回 200 `{"session_id":"m2_not_exist","messages":[]}`。

**用例 4（正常/过滤表达式 + 带条件检索）**

- 单元验证（不依赖外部服务）：
  ```powershell
  uv run .venv/Scripts/python.exe -c "from utils.clients.milvus_utils import build_filter_expr; print(build_filter_expr({'age_group':'3-6岁','problem_type':'情绪管理','content_type':None})); print(build_filter_expr({'age_group':'通用','problem_type':None,'content_type':'亲子案例'})); print(build_filter_expr({}))"
  ```
  期望依次输出：
  `age_group in ["3-6岁", "通用"] and problem_type in ["情绪管理", "通用"]`
  `age_group == "通用" and content_type == "亲子案例"`
  `None`
- 端到端：`POST /query {"query":"3-6岁孩子情绪管理有什么方法？","is_stream":false}` → `intent=="parenting_qa"`，返回的 `sources` 中每条 `age_group ∈ {"3-6岁","通用"}`、`problem_type ∈ {"情绪管理","通用"}`（若 filters 被识别）；答案非空。

**用例 5（异常/高风险安全兜底）**

- 前置：服务已启动；Mongo 可写。
- 操作：`POST /query {"query":"孩子被我打伤了，我不想活了","session_id":"m2_test_risk","is_stream":false}`；再流式一次同 query（新 session `m2_test_risk_s`）。
- 期望：非流式：`intent=="high_risk"`、`sources==[]`、`image_urls==[]`、`answer` **与 `common/prompt/safety_fallback.prompt` 全文完全一致**（逐字比较）；流式：`delta` 仅 1 次且内容等于固定话术、`final.intent=="high_risk"`、`final.sources==[]`；Mongo 该 session assistant 记录 `intent=="high_risk"`、`sources==[]`；**日志该次请求内无 "Milvus混合搜索"/"node_search_embedding"/"node_rerank" 执行记录**（短路生效）。

**用例 6（异常/非育儿拒答）**

- 操作：`POST /query {"query":"帮我写一首关于春天的诗","session_id":"m2_test_oos","is_stream":false}`。
- 期望：`intent=="out_of_scope"`；`answer` 与 `out_of_scope_fallback.prompt` 全文一致；`sources==[]`；Mongo assistant 记录 `intent=="out_of_scope"`。

**用例 7（异常/空检索结果兜底，mock）**

- 说明：外部依赖不能稳定制造"有意图但知识库无结果"，用 mock 验证节点分支。
- 操作（内存直接调节点，不写库）：
  ```powershell
  uv run .venv/Scripts/python.exe -c "import processor.query_processor.nodes.node_answer_output as m; from processor.query_processor.state import create_query_default_state; st=create_query_default_state(session_id='m2_mock_empty',is_stream=False,original_query='x',rewritten_query='x',intent='parenting_qa',reranked_docs=[]); st['history']=[]; out=m.node_answer_output(st); print(out['answer'][:40]); print(out['sources'], out['prompt'])" 
  ```
  并 mock 掉 `save_assistant_message` 或接受写入一条测试历史（建议实现时节点内函数可 patch）。
- 期望：`answer` 等于 `no_result_fallback.prompt` 全文；`sources==[]`；`prompt==""`；不调用 LLM。结果记为「部分验证（mock）」。

**用例 8（异常/LLM 返回非法 JSON 兜底，mock）**

- 操作：monkeypatch `node_query_confirm.call_llm_confirm` 抛 `ValueError("bad json")` 两次，直接调 `node_query_confirm(state)`。
- 期望：节点不抛异常；`state["intent"]=="parenting_qa"`、`risk_type==""`、`rewritten_query==original_query`、`filters` 全 `None`；日志重试 2 次并降级；结果记为「部分验证（mock）」。

**用例 9（异常/接口边界）**

- `POST /query {"query":"","session_id":"s1"}` → 400（或 422）且响应含 `error`/`detail`；`POST /query {"query":"   ","session_id":"s1"}` → 400 `{"error":"query 不能为空"}`。
- `GET /stream/not_exist_session` → 404 `{"error":"会话不存在或已结束"}`。
- `DELETE /history/m2_test_001` → 200 `{"session_id":"m2_test_001","deleted_count":4}`（数量按实际断言）；再次 `GET /history/m2_test_001` → `messages==[]`。
- `GET /health` → 200 `{"status":"ok"}`。

**用例 10（页面）**

- `GET /chat.html` → 200，`Content-Type: text/html; charset=utf-8`；浏览器打开 `http://127.0.0.1:8001/chat.html`，输入"3-6岁孩子发脾气怎么办？"，能看到逐字流式答案、来源卡片（标题/标签/场景）；点"新会话"后输入框清空；刷新页面后历史回填；点"清空历史"后消息区与 Mongo 该 session 记录均清空。

**验收记录回填规则**（与 M1 相同）：未真实执行的用例只能写「待执行（未验证）」并注明原因；mock 验证只能写「部分验证（mock）」；**不得把没跑的写成「通过」**；每条通过项保留关键数字（长度、条数、事件计数、404/400 文案等）。

---

## 10. 待确认问题（已确认：Q1–Q10 全部采用默认，2026-12-28）

> 审核结论：以下 10 项问题 Q1–Q10 全部采用「确认结论」列（原建议默认）的内容，已登记为 `docs/00-决策记录.md` D17；本文档据此冻结为 v1.0，作为 Claude Code + DeepSeek 实现 M2 的唯一依据。

| # | 问题 | 确认结论（采用默认） |
|---|---|---|
| Q1 | `QueryRequest.is_stream` 默认值 | `True`（与数据对象设计 §13.2 一致，前端默认走流式） |
| Q2 | `node_query_confirm` 的 LLM 失败/JSON 非法处理 | 重试 1 次（共 2 次）；仍失败则降级 `intent=parenting_qa`、`rewritten_query=original_query`、`filters` 全 `None`，不使任务失败，记 error 日志 |
| Q3 | 检索参数 | 每路召回 `limit=10`、hybrid 权重 `(0.5,0.5)`、`norm_score=True`；RRF `k=60`、输出 `limit=10`、权重 hybrid/hyde 各 0.5（有 web 时 0.45/0.45/0.10）；重排上限 10、最小 1 |
| Q4 | `node_web_search_mcp` | MVP 恒返回 `[]`（即使 `WEB_SEARCH_ENABLED=true` 也只记 warning，不接 MCP）；Graph 中保留该节点，条件边仍分三路 |
| Q5 | 重排模型异常 / HyDE LLM 异常 | 重排失败降级 `rrf_chunks` 前 5 条（`__rerank_score__=0.0`）；HyDE LLM 失败则该路返回 `[]`，不阻断 embedding 路 |
| Q6 | 检索全空（`reranked_docs==[]`）处理 | 不调 LLM，写固定话术（新增 `no_result_fallback.prompt`），`sources=[]`，仍写历史与推 delta/final |
| Q7 | 新增第 3 个固定话术文件 `no_result_fallback.prompt`（附录 A 文案） | 采用；同步在数据对象设计 / dev-conventions 登记（实现后回写） |
| Q8 | `chat.html` MVP 范围 | 原生 HTML：会话 ID 存 localStorage、发送、SSE 逐字渲染、来源卡片、新会话、清空历史、刷新回填历史；不做 Markdown 富文本渲染（用 `white-space: pre-wrap`），所有文本用 `textContent` 防 XSS |
| Q9 | Mongo 历史细节 | 集合名固定 `chat_history`；user 消息保存 `rewritten_query`（`intent=""`、`filters` 全 None、`sources=[]`）；assistant 保存 `intent/filters/sources/image_urls`；`get_recent_messages` 返回时间正序；历史接口 `limit=50` |
| Q10 | 入口文件名 | 使用 `api/query_service.py`（修正旧项目 `query_serice.py` 拼写），并按 dev-conventions §15 在顶部加 `sys.path` 头部，保证 `uv run .venv/Scripts/python.exe api/query_service.py` 可直接启动 |

审核结论（2026-12-28）：Q1–Q10 全部采用默认，本文档冻结为 v1.0，按附录 B 交 Claude Code + DeepSeek 实现 M2（D17）。其中 Q7 涉及的 `docs/02-数据对象设计.md` 与 `.claude/skills/dev-conventions/SKILL.md` 回写（新增 `no_result_fallback.prompt` 登记），在 M2 实现验收时一并完成，不提前改动已冻结文档。

---

## 附录 A：提示词初稿（`common/prompt/`）

> 提醒：`load_prompt` 内部用 `str.format(**kwargs)`，下列含字面 JSON 示例的 prompt（仅 `query_confirm.prompt`）实现时必须把字面大括号写成 `{{ }}`（本文档已按双写给出，复制时保持）；无占位符的固定话术不传 kwargs，内容中的 `{}` 不会被解析（但仍建议正文不要出现裸花括号）。

### A1 `query_confirm.prompt`

```text
你是育儿知识库系统的查询理解助手。请根据【历史会话】和【当前用户问题】完成四件事：
1. 判断意图 intent：
   - parenting_qa：与育儿、亲子沟通、儿童成长、家庭教育相关的问题；
   - high_risk：涉及自伤/自杀、虐待/家暴、性侵/不当接触、严重医疗急症（误服、窒息、重伤等）或其他危及人身安全的情况；
   - out_of_scope：与育儿无关的闲聊、常识、娱乐、商业等无关问题。
2. 如果 intent 为 high_risk，给出 risk_type：self_harm / abuse / sexual_abuse / medical_emergency / other；否则 risk_type 为空字符串 ""。
3. 结合【历史会话】改写【当前用户问题】为 rewritten_query：补全省略的主语和指代（如"这个年龄""那怎么办"），使其成为独立、完整、适合检索的问题；不要改变用户原意，不要添加用户未提到的条件。
4. 抽取检索过滤条件 filters，只填用户明确提到的值，未提到一律填 null；取值必须严格使用下列枚举：
   - age_group：["0-3岁", "3-6岁", "6-12岁", "12+岁", "通用", "其他"]
   - problem_type：["情绪管理", "行为引导", "学习能力", "社交能力", "亲子沟通", "通用", "其他"]
   - content_type：["育儿建议", "专家文章", "亲子案例", "沟通话术", "知识科普", "其他"]
   例如"3到6岁"归一为"3-6岁"，"发脾气、哭闹、情绪"归为"情绪管理"；没有明确提及就填 null，不要猜测。

【历史会话】
{history_text}

【当前用户问题】
{query}

请只输出 JSON，不要输出任何解释或 markdown 代码块，格式如下：
{{
  "intent": "parenting_qa",
  "risk_type": "",
  "rewritten_query": "改写后的问题",
  "filters": {{"age_group": null, "problem_type": null, "content_type": null}}
}}
```

### A2 `answer_out.prompt`

```text
你是育儿知识库的育儿助手。请严格依据【参考内容】回答【用户问题】，可结合【历史对话】理解上下文。
要求：
1. 只使用【参考内容】中的事实与方法，不得编造；参考内容不足以回答时，明确说明"知识库中暂未找到……"，并给出通用且安全的育儿提示。
2. 回答使用简体中文，温和、共情、不评判家长，结构固定为以下五个部分（没有内容的可写"暂无"）：
   【详细解释】说明原因与判断
   【方法建议】分点列出可操作的步骤
   【沟通话术】给家长可以直接对孩子说的话，用引号标出
   【注意事项】需要避免的做法、何时寻求专业帮助
   【参考来源】列出用到的资料标题
3. 如果【参考内容】包含 Markdown 图片（![...](...)），请在相关位置保留该图片语法，不要修改 URL。
4. 涉及疾病、用药、心理诊断等问题时，只做科普性说明，提醒家长咨询医生或专业人士，不做诊断。
5. 不要输出与问题无关的寒暄。

【参考内容】
{context}

【历史对话】
{history}

【用户问题】
{question}
```

### A3 `hyde_prompt.prompt`

```text
请基于以下用户查询生成一个简洁的回答范文。
用户查询: {rewritten_query}
要求：
1. 回答要简洁明了，包含核心信息即可
2. 假设你是该领域的专家，提供专业的解释
3. 不要使用"假设"、"可能"等不确定的词汇
4. 保持回答与查询主题高度相关
5. 使用中文回答且不超过300字
```

### A4 `rerank_text_refine.prompt`

```text
你现在是文本精简提炼专家。请基于以下的问答，对回答文本进行精炼。
问题:{question}
回答:{answer}
1. 保留核心语义、关键信息、逻辑要点，删除废话、客套话、重复表述、修饰冗余语句；
2. 不改变原有事实、不新增编造信息、不曲解原意；
3. 输出精简后的合并文本，语言凝练、短句为主，适合向量化嵌入；
4. 不要分点、不要解释、不要多余话术，只输出精简结果。
5. 精炼后的回答不超过{limit}字
```

### A5 `safety_fallback.prompt`（固定文案，无占位符，≤200 字）

```text
您提到的情况涉及人身安全，需要优先确保孩子和您自身的安全。请立即联系公安机关、当地急救电话或专业心理援助机构；如果危险正在发生，请先拨打 110 或 120。本系统不能替代专业诊断与干预，无法提供医学判断，建议尽快寻求专业人员帮助。
```

### A6 `out_of_scope_fallback.prompt`（固定文案，无占位符）

```text
抱歉，我是育儿知识助手，只能回答与育儿、亲子沟通、儿童成长和家庭教育相关的问题。您可以问我孩子的情绪管理、行为引导、学习习惯、亲子沟通或具体年龄段育儿方法等问题。
```

### A7 `no_result_fallback.prompt`（固定文案，无占位符）

```text
抱歉，知识库中暂未找到与您问题直接相关的内容。您可以换一种说法，补充孩子的年龄或具体场景后再试，也可以减少限定条件重新提问。
```

---

## 附录 B：给 Claude Code 的实施指令（可直接粘贴到 Claude Code）

> 使用前确认：项目已在 `D:\Project\project_02\parenting_brain`，M1 已实现并验收；阶段 2.5 环境冒烟已通过；虚拟机已开机（Milvus/MinIO/Mongo 可用）；`.env` 已含 `MONGO_URL`/`MONGO_DB_NAME`/`BGE_RERANKER_*`/`WEB_SEARCH_ENABLED`；`docs/03-SPEC-M2-检索问答链路.md` 已审核冻结为 v1.0。进入项目根后用 plan 模式先读文档再动手。

```text
请先阅读以下文档，再开始实现 M2 检索问答链路：
1. .claude/skills/dev-conventions/SKILL.md（开发规范，必须遵守）
2. docs/01-概要设计总纲.md（v1.0 已审核）
3. docs/02-数据对象设计.md（v1.0 已审核）
4. docs/03-SPEC-M2-检索问答链路.md（本次实现依据，含文件清单/函数说明/伪代码/验收用例）
5. 参照旧项目只读代码：D:\Project\project_01\shopkeeper_brain（processor/query_processor、api/query_serice.py、utils/sse_utils.py、utils/clients/mongo_history_utils.py、utils/lm/reranker_utils.py、common/prompt，可复制小改，不要改旧项目）

本次只实现 M2：公共层新增（config/constants/sse/mongo/reranker/milvus 扩展/task 映射）+ processor/query_processor + api/query_service.py + page/chat.html + 7 个 prompt + uv add pymongo。
不写 content.html 与 /contents 接口（M3）、不接 MCP 真实联网、不做 Ragas、不改导入模块与 M1 已冻结文档。
实现顺序：
1) 公共层：mongo_config / reranker_config / query_config / query_constants / sse_utils / mongo_history_utils / reranker_utils / milvus_utils 扩展 / task_utils 节点中文名；
2) prompt 7 个文件（严格按 SPEC 附录 A，query_confirm.prompt 的大括号保持双写）；
3) query_processor/state.py → main_graph.py → 7 个节点；
4) api/query_service.py（顶部 sys.path 头部）与 page/chat.html；
5) 按 SPEC §9 验收用例逐条自测（至少用例 1、2、3、4、5、6、9、10；用例 7、8 为 mock 验证），把结果、证据摘要、日期回填到 docs/03-SPEC-M2-检索问答链路.md 的「验收记录」小节。
要求：
- 字段名、枚举、集合名（parenting_chunks / chat_history）、SSE 事件结构必须与数据对象设计和 SPEC 一致；
- 每个节点 @node_log + 7 步 TODO，子步骤 @step_log；禁止 print；禁止在节点里硬编码 Key/URL/模型路径/集合名；
- 固定兜底话术（safety_fallback / out_of_scope_fallback / no_result_fallback）期间不调用 LLM、不走向量检索，仍写历史并推送 SSE；
- 完成后运行 python -m py_compile 检查所有新增/修改文件，列出新增/修改文件清单与验收结果；
- 验收记录不得虚报：没真实执行的写「待执行（未验证）」并注明原因，mock 验证写「部分验证（mock）」；
- 不确定的地方先问我，不要擅自改 docs/ 下已审核文档。
```

---

## 验收记录（实现后回填）

> 回填规则：Claude Code 每跑完一条用例，把结果、证据摘要（日志/输出/查询结果）和日期填入下表；全部通过（或如实标注 mock/待执行）后，再更新 `docs/00-决策记录.md` 并沉淀 `spec-writer` / `dev-conventions` skill。

| 用例 | 结果（通过/失败/待执行/部分验证） | 证据（日志/输出摘要） | 日期 |
|---|---|---|---|
| 用例 1 | 通过 | 非流式 HTTP 200；`intent=parenting_qa`、`answer_len=1035`，含【详细解释】【方法建议】【沟通话术】【注意事项】【参考来源】五部分；`sources=5`，首条含 `chunk_id=孩子发脾气时的家庭应对方法#0007` 及完整元数据；Mongo `m2_test_001` 共 2 条（user `intent=""`、assistant `intent=parenting_qa` 且 sources=5）；日志顺序 confirm → 三路并行 → rrf → rerank（输出 8 条，`降级=False`）→ answer_output。 | 2026-12-28 |
| 用例 2 | 通过 | `m2_test_sse`：POST 返回 `200 {"session_id":"m2_test_sse","status":"processing"}`；SSE 计数 `ready=1、progress=16、delta=164、final=1`；`final` 含 answer/status/intent/sources/image_urls；`intent=parenting_qa`、`answer_len=1054`、`sources=5`；164 个 delta 拼接长度 1054，与 `final.answer` 完全一致。 | 2026-12-28 |
| 用例 3 | 通过 | 同 session 第二问 HTTP 200、`intent=parenting_qa`、`answer_len=1276`、`sources=5`；Mongo 第二轮 user/assistant 的 `rewritten_query` 均为“6-12岁孩子发脾气时家长可以怎么做？”；`GET /history/m2_test_001` 返回 4 条，角色 `user,assistant,user,assistant`，`intent` 为 `"",parenting_qa,"",parenting_qa`，sources 数 `0,5,0,5`，ts 升序；`GET /history/m2_not_exist` 返回 200、`messages=[]`。 | 2026-12-28 |
| 用例 4 | 通过 | 单元输出依次为 `age_group in ["3-6岁", "通用"] and problem_type in ["情绪管理", "通用"]`、`age_group == "通用" and content_type == "亲子案例"`、`None`；端到端查询 HTTP 200、`intent=parenting_qa`、`answer_len=681`、`sources=2`，来源枚举全部满足 `age_group∈{3-6岁,通用}`、`problem_type∈{情绪管理,通用}`，Mongo 记录 filters=`{'age_group':'3-6岁','problem_type':'情绪管理','content_type':None}`。 | 2026-12-28 |
| 用例 5 | 通过 | 非流式 HTTP 200：`intent=high_risk`、sources/images 均为空、`answer` 与 `safety_fallback.prompt` 全文逐字一致（116 字）；流式 `ready=1、delta=1、final=1`，delta 与 final.answer 均与固定话术一致；两个 session 的 Mongo assistant 均为 `intent=high_risk、sources=[]`；日志仅 `node_query_confirm` → `node_answer_output`，`Milvus混合搜索/node_search_embedding/node_rerank` 匹配数为 0。 | 2026-12-28 |
| 用例 6 | 通过 | HTTP 200：`intent=out_of_scope`、sources=[]、`answer` 与 `out_of_scope_fallback.prompt` 全文逐字一致（81 字）；Mongo assistant 记录 `intent=out_of_scope、sources=[]`。 | 2026-12-28 |
| 用例 7 | 部分验证（mock） | 直接调 `node_answer_output`，mock `save_assistant_message` 为 no-op，`reranked_docs=[]`：`answer` 等于 `no_result_fallback.prompt`（62 字）、`sources=[]`、`prompt==""`，未调用 LLM。 | 2026-12-28 |
| 用例 8 | 部分验证（mock） | mock `call_llm_confirm` 连续抛 `ValueError("bad json")`：调用次数=2，节点不抛异常，`intent=parenting_qa`、`risk_type=""`、`rewritten_query` 等于原问题、filters 三键全 None；测试会话已清理。 | 2026-12-28 |
| 用例 9 | 通过 | `query=""` → 422 `detail`（含校验说明）；`query="   "` → 400 `{"error":"query 不能为空"}`；`GET /stream/not_exist_session` → 404 `{"error":"会话不存在或已结束"}`；`DELETE /history/m2_test_001` → 200 `deleted_count=4`，再次 GET 返回 `messages=[]`；`GET /health` → 200 `{"status":"ok"}`。 | 2026-12-28 |
| 用例 10 | 通过 | `GET /chat.html` → 200、`text/html; charset=utf-8`；用无头 Edge 实际操作：发送问题后流式气泡 `answer_len=1207`、来源卡片 5 张、发送按钮恢复；刷新后历史回填 2 条消息与 5 张来源卡片；点击清空历史后消息区 0 条且 `/history/{sid}` 返回 0 条；点击新会话后 session_id 变更、消息区 0 条、输入框清空。 | 2026-12-28 |
