---
name: dev-conventions
description: 育儿知识库项目开发规范。写代码、实现节点、新增接口或配置、评审代码时必须遵守。触发词：写代码、实现节点、新增接口、新增配置、评审代码、开发规范、编码规范。
---

# 育儿知识库 开发规范（v1.1 · 持续维护）

> 维护规则：每完成一个模块验收，如产生新的约定，追加/修订对应条目，并在文末「变更记录」记一笔。本文件是项目唯一的开发规范来源；与 `docs/01-概要设计总纲.md` 冲突时以本文件为准并回头修订总纲。2026-12-28 审核结论（总纲 §10 D1–D8）已合入本版。

## 1. 分层与依赖方向

```text
api/（接口层，FastAPI）
  → processor/<x>_processor/（LangGraph 图与节点）
    → utils/ · common/（工具、客户端、配置、日志、常量）
```

- 禁止反向依赖（utils 不得 import processor / api）。
- 节点不直接 `new` 外部客户端，统一走 `utils/clients/`、`utils/lm/` 的封装函数。
- 配置只从 `common/config/*_config.py` 读取，不在业务代码里 `os.getenv`。

## 2. 命名规范

| 对象 | 规则 | 例 |
|---|---|---|
| 文件 / 函数 / 变量 | snake_case | `node_document_split.py`、`get_llm_client()` |
| 节点文件 | `node_<name>.py`，函数 `node_<name>` | `node_metadata_extract.py` → `def node_metadata_extract(state)` |
| 步骤函数 | 独立函数 + `@step_log("<step>")` | `def validate_and_get_data(state)` |
| 类 | CamelCase | `QueryGraphState`、`LLMConfig` |
| 常量 | UPPER_SNAKE | `RERANK_MAX_TOPK`、`TASK_STATUS_PROCESSING` |
| state 字段 | snake_case，与数据对象设计一致 | `rewritten_query`、`reranked_docs`、`doc_metadata` |
| 枚举常量 | 放 `common/constants/enums.py`，UPPER_SNAKE 元组 | `AGE_GROUPS`、`PROBLEM_TYPES` |

## 3. 节点编写模板（7 步 TODO）

```python
@node_log("node_xxx")
def node_xxx(state: QueryGraphState):
    # 1. 登记运行中任务
    add_running_task(state["session_id"], sys._getframe().f_code.co_name, state.get("is_stream"))
    # 2. 校验入参（缺失则 raise ValueError 并 logger.error）
    # 3. 核心处理（复杂逻辑拆成 @step_log 小函数）
    # 4. 写回 state
    state["xxx"] = ...
    # 5. 登记已完成任务
    add_done_task(state["session_id"], sys._getframe().f_code.co_name, state.get("is_stream"))
    return state
```

- 每个节点只做一件事；复杂逻辑必须拆成独立函数，不要写 200 行长函数。
- 节点内不要吞异常；由接口层/图外层统一兜底并更新任务状态为 failed。

## 4. 配置规范

- 新增环境变量：`common/config/xxx_config.py`（dataclass + `os.getenv`）→ `.env` → `.env.example`，三处同步。
- 禁止在代码里硬编码 API Key、URL、模型路径、集合名（可放配置或常量文件）。
- `.env` 不进 git；`.env.example` 只留键名与示例值。
- 运行期 LLM 固定用百炼 `qwen-flash`（复用 `.env` 现有 `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `LLM_DEFAULT_MODEL`）；MCP 联网搜索由 `WEB_SEARCH_ENABLED` 开关控制，MVP 默认 `false`。
- `.env` 只在 `common/config/__init__.py` 统一加载一次：`load_dotenv(PROJECT_ROOT / ".env")`（`PROJECT_ROOT` 来自 `utils.path_util`，不依赖当前工作目录）；其余 `*_config.py` 不再各自调用 `load_dotenv()`。

## 5. 提示词规范

- 放 `common/prompt/<name>.prompt`，占位符统一 `{var}`（`str.format` 风格）。
- 通过 `load_prompt("name", var1=..., var2=...)` 加载，禁止在代码里拼长 prompt 字符串。
- **字面大括号必须双写**：`load_prompt` 内部执行 `raw_prompt.format(**kwargs)`，prompt 里出现的 JSON 输出示例等字面 `{` `}` 要写成 `{{` `}}`（渲染后恢复单括号）；否则会 `KeyError`/`ValueError`。无占位符的固定话术加载时不传 kwargs。
- prompt 改动要同步该节点的验收用例，纳入 SPEC 的「验收用例」。
- 固定话术（不改写、不交给 LLM）：`safety_fallback.prompt`（高风险）、`out_of_scope_fallback.prompt`（非育儿拒答）、`no_result_fallback.prompt`（检索全空兜底，M2），同样放 `common/prompt/`。

## 6. State 规范

- `processor/<x>_processor/state.py`：`TypedDict` 类 + 默认字典 + `create_<x>_default_state(**overrides)`（深拷贝后 update）。
- 新增 state 字段必须同步：TypedDict 注解、默认值、`docs/02-数据对象设计.md`、SPEC 数据结构章节。
- 串行节点返回 `state`（原地修改）；不要新建一个 dict 丢掉其他节点写入的字段。
- **LangGraph 并行分支例外（M2 沉淀）**：同一 super step 并行执行的多个节点（如检索图的三路检索）**只能返回本路写入字段的部分 dict**（如 `{"embedding_chunks": chunks}`），不得返回完整 `state`；`state` 同时有 `TypedDict` 与默认值字典，允许返回部分键。否则并行节点对 `session_id`、`is_stream` 等共享键各写一次，LangGraph 会按「同键多值」报 `InvalidUpdateError`。下游汇聚节点（如 `node_rrf`）再统一读齐各路字段。

## 7. 日志与异常

- 统一 `from common.logging.logger import logger, node_log, step_log`；禁止 print 调试。
- 关键分支打 info/debug，异常打 `logger.error(..., exc_info=True)`。
- 外部服务（Milvus / MinIO / Mongo / LLM / VL / MinerU）调用必须有超时与异常包装，重试放 client 层。
- 单条失败不得阻塞整批（导入多文件、评估多问题要逐条 try/except 并记录）。

## 8. 接口与 SSE

- 请求/响应模型用 Pydantic `BaseModel` + `Field(...)`；必填用 `...`。
- SSE 事件名固定：`ready`（`{}`）、`progress`（`{"status": "...", "done_list": [...], "running_list": [...]}`，由 `task_utils._push_progress` 推送，兼容事件、前端可忽略）、`delta`（`{"delta": "..."}`）、`final`（`{"answer": ..., "status": "completed", "intent": ..., "sources": [...], "image_urls": [...]}`）、`error`（`{"error": "..."}`）。
- 固定话术短路与检索全空兜底：`delta` 一次性推送全文（不逐字流式），之后接口层再推 `final`；固定话术期间不调用 LLM。
- 流式接口：`POST /query` 立即返回 `session_id`，后台跑图；客户端再 `GET /stream/{session_id}` 订阅。
- 错误响应结构统一 `{"error": "..."}`；HTTP 状态码语义正确。

## 9. 存储命名（已确认）

| 存储 | 名称 | 说明 |
|---|---|---|
| Milvus 集合 | `parenting_chunks` | 切片 + 向量 + 标量元数据（配置键 `CHUNKS_COLLECTION`） |
| Milvus 集合 | `parenting_docs` | 文档级元数据 + 文档向量（配置键 `DOCS_COLLECTION`） |
| MongoDB 库 | `parenting_kb` | 会话历史集合 `chat_history` |
| MinIO bucket | 取 `MINIO_BUCKET_NAME`（默认 `parenting-knowledge-files`） | 原始文件 / 图片；可复用旧 bucket |

- 幂等写入：插入前按 `file_title == '{file_title}'` 删除旧数据（两个集合都要删）。
- 查询过滤字符串必须经 `escape_milvus_string_utils` 转义。

## 10. Git 提交规范

- 小步提交：一个可验证变更一次 commit；每模块验收通过后提交。
- 格式：`feat(import): 新增元数据抽取节点`、`fix(query): 修正过滤条件为空时的检索`、`docs: 补充 SPEC-M1`、`chore: 更新依赖`。

## 11. 枚举与兜底规范（D6）

- 枚举常量与归一化函数集中在 `common/constants/enums.py`，禁止在节点里散落写中文字符串列表。
- 内容类型：育儿建议 / 专家文章 / 亲子案例 / 沟通话术 / 知识科普 / **其他**。
- 年龄段：0-3岁 / 3-6岁 / 6-12岁 / 12+岁 / **通用** / **其他**。
- 问题类型：情绪管理 / 行为引导 / 学习能力 / 社交能力 / 亲子沟通 / **通用** / **其他**。
- 抽取结果必须过 `normalize_*`：缺失/非法值 → `其他`；明确跨范围内容 → `通用`。
- 检索过滤时，具体值自动并入 `通用`（如 `age_group in ["3-6岁", "通用"]`）。

## 12. 高风险安全兜底规范（D8）

- 触发意图：`intent` ∈ `parenting_qa` / `out_of_scope` / `high_risk`；高风险细分 `risk_type` ∈ `self_harm` / `abuse` / `sexual_abuse` / `medical_emergency` / `other`。
- 高风险或非育儿问题：`node_query_confirm` 直接写入固定话术 `answer`，条件边短路到 `node_answer_output`，**不走向量检索、不走向量搜索、不让 LLM 自由生成医疗诊断**。
- 固定话术从 `common/prompt/safety_fallback.prompt` / `out_of_scope_fallback.prompt` 读取；禁止在代码里临时改写文案。
- 仍然要：写 MongoDB 历史（`intent` 字段标记）、通过 SSE 正常推送 delta/final。
- 固定话术必须包含"建议联系专业机构/就医，紧急情况拨打当地急救或报警电话"之类的安全提示。
- 检索全空（`parenting_qa` 且 `reranked_docs==[]`）：不调用 LLM，`answer` 取 `no_result_fallback.prompt`，`sources=[]`、`image_urls=[]`、`prompt=""`，仍写历史并推送 SSE（D17/Q6）。

## 13. 任务状态与内容浏览（D4 / D7）

- 导入任务状态仅放内存（`utils/task_utils.py`），重启丢失可接受；新增节点必须同步 `_NODE_NAME_TO_CN` 中文映射。
- `content.html` 只读：只暴露查询接口（`GET /contents`、`GET /contents/{doc_id}`），不提供编辑/删除/重跑；不返回向量字段；不泄露 `.env`。

## 14. 交付前自检清单

- [ ] `python -m py_compile` 通过，import 无遗漏
- [ ] 命名、拼写、类型注解正确
- [ ] 边界：空列表、空字符串、None、空检索结果已处理
- [ ] 无硬编码 Key/URL/路径；配置项三处同步
- [ ] 日志齐全，异常有兜底且能定位
- [ ] 状态字段读写与数据对象设计/SPEC 一致
- [ ] 枚举值均过 `normalize_*`，过滤条件已并入「通用」
- [ ] 高风险/非育儿路径不触发检索与 LLM 生成
- [ ] 运行验收用例通过（至少 1 条正常 + 1 条异常 + 1 条高风险兜底）
- [ ] 验收记录如实回填：未真实执行的用例写「待执行（未验证）」，mock 的写「部分验证（mock）」，不得把没跑的写成「通过」；依赖外部服务（MinerU/VLM）的用例单独标注
- [ ] 新增的 `api/*.py` 入口已加 `sys.path` 头部；未在 `*_config.py` 里重复 `load_dotenv()`；`.prompt` 中字面大括号已双写
- [ ] LangGraph 并行分支节点只返回本路字段的部分 dict，未返回完整 `state`（M2）
- [ ] 固定兜底话术（`safety_fallback` / `out_of_scope_fallback` / `no_result_fallback`）期间不调用 LLM、不走向量检索，仍写历史并推 SSE（M2）
- [ ] Milvus 标量过滤的字符串值（`doc_id` / `file_title` / 筛选值）已过 `escape_milvus_string`；接口响应与页面不返回向量字段、`file_title`、`.env` 键名（M3）
- [ ] 只读内容浏览接口参数（`page`/`page_size`）越界自动纠正不报 422；筛选非法枚举返回 200 空结果（M3，D19）
- [ ] 大 PDF 切分的页数阈值/总页数阈值统一走 `mineru_config` + `normalize_split_limits`（代码钳制 ≤200），节点内不硬编码 200/2000；合并后 `{stem}.md` 与 `{stem}/images/` 位置与单次解析一致，下游节点不感知 `parts/`（M1A，D22）
- [ ] 改 `answer_out.prompt` 等答案类提示词时保留五段标题（无内容写“暂无”）与既有 3 个占位符，不多不少；切片预处理（标题归一化）/残片过滤作为纯函数插在 `step_1` 后、`step_3` 后，不改 `step_1–step_5` 既有行为且过滤在 `step_5` 编号/备份之前；两份切片产物（JSON 与 Milvus）的 `chunk_id` 仍从 `#0000` 连续（M2A，D24）
- [ ] Ragas 评估前后对比按**共同有效题集**算均值并注明空值题号，不拿不同题集的“各 N 条有效均值”直接比；答案不得出现参考内容之外的事实（M2A 验收，D25）
- [ ] 过滤降级只在 `milvus_utils.hybrid_search_with_filter_fallback` 内做：0 命中且带 `content_type` 才降级、最多重查 1 次、用拷贝不改入参、复用同一份向量、只写日志不写 state；两路检索节点向量化仍只调 1 次；`query_confirm.prompt` 的 `content_type` 默认 null（明确点名形态才填）（M2B，D26）

## 15. 服务入口与启动（M1 沉淀）

- `api/*.py` 作为脚本直接运行时，`sys.path[0]` 是 `api/` 目录，会报 `No module named 'common'`。入口文件顶部在业务 import 之前加：
  ```python
  import sys
  from pathlib import Path

  sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
  ```
- 启动命令（项目根目录）：`uv run .venv/Scripts/python.exe api/file_import_service.py`（8000）；M2 `api/query_service.py`（8001）同样处理。
- 任务状态等内存态在服务重启后丢失（D7 可接受），验收时重启服务后要重新上传/查询。

## 16. BGE-M3 向量化（M1 沉淀）

- 统一用 `FlagEmbedding.BGEM3FlagModel` 懒加载单例（包名小写 `flagembedding`，导入名 `FlagEmbedding`）；`pymilvus.model` 不在依赖里，禁止引用。
- `generate_embeddings(texts)` 返回 `{"dense": [...], "sparse": [...]}`：`dense` 为 1024 维 list[float]（长度必须 1024，否则 `ValueError`）；`sparse` 的 key 统一转 `int`（`dict[int, float]`）并走 `normalize_sparse_vector`；空 sparse 只告警。
- chunk 向量文本 = `article_title + "\n" + content`；doc 向量文本 = `article_title + "\n" + scenario`；分批大小 5。

## 17. 检索问答链路（M2 沉淀）

- 检索图 `processor/query_processor/main_graph.py`：`node_query_confirm` → 条件边（`answer` 非空短路到 `node_answer_output`，否则并行三路 `node_search_embedding` / `node_search_embedding_hyde` / `node_web_search_mcp`）→ `node_rrf` → `node_rerank` → `node_answer_output`。并行三节点只返回本路字段 dict（见 §6）。
- 入口 `api/query_service.py`（8001）顶部带 `sys.path` 头部；`/query` 流式时先建 SSE 队列再 `BackgroundTasks` 跑图，`/stream/{session_id}` 订阅；`/history/{session_id}` 读/删；参数默认值见 SPEC-M2 §4（`is_stream=True`，历史 `limit=50`）。
- Reranker 用 `FlagEmbedding.FlagReranker(model_name_or_path=..., devices=reranker_config.device, use_fp16=bool(fp16))` 懒加载单例（`devices` 而非 `device`）；**加载可能在 `compute_token_number` 阶段触发**，所以节点的重排降级 try/except 要覆盖「加载 + 分词 + 打分」整个流程（失败降级 `rrf_chunks` 前 5 条，`__rerank_score__=0.0`）。
- 历史集合名 `chat_history` 作为常量 `HISTORY_COLLECTION = "chat_history"` 写在 `utils/clients/mongo_history_utils.py`（D17/Q9，不另加环境变量）；`get_recent_messages` 返回时间正序；user 消息保存 `rewritten_query`（`intent=""`、`filters` 全 None、`sources=[]`）。
- `chat.html` 原生 HTML/CSS/JS：会话 ID 存 `localStorage`，`EventSource` 监听 `ready/progress/delta/final/error`；所有文本用 `textContent` 写入防 XSS；答案用 `white-space: pre-wrap`，不做 Markdown 富文本渲染（D17/Q8）。
- 固定话术三件套：`safety_fallback` / `out_of_scope_fallback` / `no_result_fallback`，加载时不传 kwargs；空检索不调 LLM（D17/Q6/Q7）。

## 18. 内容浏览链路（M3 沉淀）

- 只读，不提供编辑/删除/重跑/上传（D4）。字段白名单集中在 `common/constants/content_constants.py`：列表 10 字段（`DOC_LIST_OUTPUT_FIELDS`）、详情 11 字段（列表 + `source_url`）、切片 5 字段（`chunk_id`/`title`/`parent_title`/`part`/`content`）；`DOC_QUERY_LIMIT=16384`、`DEFAULT_PAGE_SIZE=20`、`MAX_PAGE_SIZE=100`；任何接口都不返回 `dense_vector`/`sparse_vector`/`file_title`。
- `utils/clients/milvus_utils.py` 新增只读查询：`list_doc_metadata()`（`filter='doc_id != ""'`）、`get_doc_metadata(doc_id)`（`limit=1`）、`list_doc_chunks(doc_id)`（按 `file_title == "..."`）；所有过滤字符串经 `escape_milvus_string`；异常记 `logger.opt(exception=True).error` 后抛 `RuntimeError`，由路由转 500。
- `api/query_service.py`：纯函数 `parse_bounded_int` / `filter_docs` / `sort_docs` / `paginate_items` / `build_doc_summary` / `build_doc_detail` / `build_chunk_items`；路由 `/content.html`、`/contents`、`/contents/{doc_id}`。`page`/`page_size` 用 `str | None` 接收后手动解析（越界钳制，不返回 422）；`page` 超总页数返回 `items=[]`、`total` 真实。筛选：具体值经 `expand_filter_value` 并入「通用」，非法枚举直接返回 200 空结果；keyword 去空格后不区分大小写匹配 `article_title`/`scenario`/`author`/`source_file`。排序：列表 `doc_id` 升序，切片 `(part, chunk_id)` 升序。错误：404 `{"error":"文档不存在"}`、500 `{"error":"查询文档列表失败" / "查询文档详情失败"}`。
- 数据量小（MVP）：先 `list_doc_metadata()` 全量取 docs，再内存筛选/排序/分页；不新增依赖与环境变量。
- `page/content.html` 原生 HTML/CSS/JS 单页双栏：元素 id 与函数名按 SPEC-M3 §3.4/§7.3（`buildQuery` / `loadList` / `renderList` / `renderDocCard` / `loadDetail` / `renderDetail` / `renderPagination` / `resetFilters`）；数据一律 `textContent` 写入，不用 `innerHTML` 拼数据；正文 `white-space: pre-wrap`；`fetch(..., {cache: 'no-store'})`；只读页无任何写操作控件。
- 验收注意：库内只有 1 篇文档时，「用例 3/9」的换页点击不可测，需在验收记录如实注明「当前只有 1 篇，上一页/下一页禁用已验证，换页不适用」，不得写成换页已测。

## 19. 带图 PDF 导入与 MinerU 上限（M1 用例 2 补验沉淀）

- MinerU 在线 API 单文件 **≤200 页**：超限时任务 `status=failed`，`extract_state=failed`，`err_msg=number of pages exceeds limit (200 pages), please split the file and try again`（`doc/儿童性格心理学.pdf` 300 页即此情况）。测试/演示用带图 PDF 须先压到 200 页以内；测试节选可用 `uv run --no-project --with pypdf` 临时抽页生成（不改项目依赖，节选件 `doc/儿童性格心理学_节选.pdf` 6 页 2 图）。
- 带图 PDF 导入图链路：`node_entry` → `node_pdf_to_md`（MinerU 上传/轮询/解压选 md）→ `node_md_img`（扫描 `{stem}/images` → VLM 摘要（≤100 字）→ 上传 MinIO `images/{file_title}/` → 替换 Markdown 图片 → 备份 `{stem}_new.md`）→ `node_document_split` → 元数据 → 向量 → Milvus。
- 用例 2 验收证据点：`/status` `status=completed` 且 `done_tasks` 含 `PDF转Markdown`、`图片摘要处理`；日志有 `完成:<hash>.jpg的视觉识别，摘要长度=`、`图片上传 MinIO 成功`、`Markdown 图片替换完成`；`output/{yyyymmdd}/{task_id}/{stem}/{stem}_new.md` 图片链接形如 `![摘要](http://192.168.74.129:9000/knowledge-base-files/images/{file_title}/{hash}.jpg)`；Milvus 切片 `content` 含摘要文本、`docs` 的 `chunk_count` 与切片数一致；MinIO 对象存在（实测 2 图 / 6 切片 / docs 1 条）。
- 已知展示小瑕疵：节点抛异常失败时该节点会残留在 `running_tasks`（如 `["PDF转Markdown"]`），`status=failed` 为准；不影响数据，不单独为此改导入框架。
- 运行产物 `output/`、日志 `logs/`、测试上传 PDF 不提交；节选 PDF 如需保留请放 `doc/` 并在验收记录注明来源页范围。

## 20. 大 PDF 切分导入（M1A 沉淀）

- 触发：`node_pdf_to_md` 的 `step_2_plan_split` 读总页数与顶层书签；总页数 `<= MINERU_MAX_PAGES_PER_PART`（默认 200，代码钳制 `<=200`）时 `len(parts)==1`，走原单次解析路径（日志「PDF 共 X 页 ≤ 单片上限 200，无需切分」，无 `parts/`）；`> 上限` 时切分；总页数 `> PDF_MAX_TOTAL_PAGES`（默认 2000）直接抛 `ValueError("PDF 页数 X 超过上限 Y，请手动拆分后再上传")`。
- 切分计划（`utils/pdf_split_utils.py::plan_pdf_parts`，纯函数）：仅在顶层书签起始页里找切点，在 `(start, start+max_pages-1]` 内取最靠后的书签页作为下一片起点，没有则硬切；保证每片 `1~上限` 页、全覆盖不重叠。`doc/儿童性格心理学.pdf` 实测 300 页顶层书签 `[2,3,5,11,13,18,195]` → `[(1,194),(195,300)]`。
- 逐片解析（`parse_parts_step`）：拆片 `parts/part_NN.pdf`、各自解压到 `parts/part_NN/`；单片上传/轮询/下载/解压异常重试 1 次（间隔 2s），仍失败抛 `RuntimeError("第 i/n 片 PDF 解析失败：…")`；轮询超时按片放宽 `min(max(600, 页数*10), 3600)`（`step_2_upload_and_poll` 的 `timeout_seconds`）。
- 合并（`merge_part_outputs`）：各片 md `strip()` 后 `\n\n` 顺序拼接为 `{local_dir}/{stem}/{stem}.md`；图片合入 `{stem}/images/`，同名同内容 sha256 去重，同名不同内容改名 `p{NN}_原名` 并**只改写该片** md 中对应图片引用；`images/` 目录不存在时不创建；合并前会清理旧的 `{stem}.md` / `{stem}_new.md` / `images/`。
- 下游无感知：合并发生在 `node_pdf_to_md` 内，`md_path` 仍写 `state`，`node_md_img` 仍扫描 `{stem}/images/`，最终 1 篇文档、1 套连续 `chunk_id`、1 份元数据；`parts/` 只留作排查，下游不读取。
- 失败原子性：合并在入库前完成，任一分片失败任务即 `failed`，不写 `md_path`、不产生半截数据。
- 依赖与配置：`pypdf`（`uv add pypdf`，已入 `pyproject.toml`/`uv.lock`）；`.env.example` 追加 `MINERU_MAX_PAGES_PER_PART=200`、`PDF_MAX_TOTAL_PAGES=2000`；`.env` 无需改（默认值生效）。配置解析 `common/config/mineru_config.py::_env_int`（缺失/空/非整数回退默认）。
- 验收证据点：日志含 `PDF 切分计划：总页数=…，单片上限=…，片数=…，计划=…`、`第 i/n 片：页 a-b，切点来源=outline/hard/end`、`第 i/n 片解析完成：页 a-b，耗时 …s`、`分片结果合并完成：片数=…，字符数=…，图片数=…，重名改写=…，去重=…`；`parts/` 下有 `part_01.pdf`、`part_02.pdf` 与对应解压目录；Milvus 切片数 = `docs.chunk_count` 且 `chunk_id` 从 `#0000` 连续到末尾；MinIO `images/{stem}/` 图片数与合并摘要一致、`raw/{task_id}/原PDF` 存在。整本 300 页约 610s（MinerU 两片 65.8s/32.7s + 拆片/合并/下游）。
- 单测要点：`plan_pdf_parts` 不变量（起点 1、终点 total、相邻连续、每片 `1~max`）、`normalize_split_limits` 钳制、`merge_part_outputs` 去重/改名/缺 md 抛 `RuntimeError`、`step_2_plan_split` 超总页数抛 `ValueError`；mock 用例（重试/失败不合并）如实写「部分验证（mock）」。

## 21. 答案精细度与切片修复（M2A 沉淀）

- `answer_out.prompt`（v1.1）规则：先答后展（【详细解释】开头 1–3 句给结论）；按题型裁剪——事实/列举型（是什么/哪几种/有哪些/区别）在【详细解释】逐条列全要点，参考内容只是目录/标题时照标题逐条列、**不得替每条补写正文**，【方法建议】【沟通话术】【注意事项】写“暂无”；咨询型（怎么办/如何引导/怎么沟通）保留完整五段；只依据参考内容、不补充常识性扩展；全文一般 ≤500 字（验收放宽 ≤600）；【参考来源】只列实际用到的、≤3 条；五段标题始终保留（M2 用例 1 兼容）；占位符仍只有 `{context}` `{history}` `{question}`。
- 切片标题归一化（`node_document_split.py::step_1b_normalize_chapter_headings`，纯字符串）：`#{2,6}` 级且匹配 `^(#{2,6})\s+(面对.+?孩子[，,].*?妙招)\s*$` 的行改写为 `# {标题}`（`MAJOR_SECTION_HEADING_PATTERN`）；跳过 ``` / ~~~ 围栏代码块；只改内存中的 `md_content`（作为局部变量传给 `step_2`），**不回写 md 文件**；已在 `#` 一级的行天然不匹配，函数幂等；`promoted` 计数写 info 日志。根因是 MinerU 把“面对表现型孩子 / 面对思考型孩子”标成 `##`，标题栈被覆盖导致 28 个切片丢父标题。
- 章标题残片过滤（`step_3b_drop_chapter_title_residue`，纯列表）：取 `body` 时若 `content` 首行 `strip()` 以 `#` 开头则剥掉首行（细切块 `title` 带 `_1` 后缀、首行是父标题，**不能**用 `title + "\n"` 去切）；`body` 非空行仅 1 行 + 长度 < `RESIDUE_MAX_BODY_CHARS`(50) + 匹配 `^第[一二三四五六七八九十百零〇两0-9]+章(\s|$)` + 不含 `![` → 丢弃；`dropped` 非空写 info 日志（最多前 5 个 title）；过滤后为空抛 `ValueError("切片过滤后为空")`；在 `step_3` 后、`step_4`/`step_5` 之前执行，保证 `chunk_id` 连续重排与备份 JSON 一致。
- 重导与评估留痕：改切片逻辑后用现有 `POST /upload` 按整本重传（同 `file_title` 先删后插，幂等），不写重导脚本、不清理旧 MinIO 对象；重导前 `cp eval/qa_result.csv eval/qa_result_before_ac.csv`；重导后核对 chunks 数 = `docs.chunk_count`、`chunk_id` 连续、title 断言（含修复父标题的块数、旧标题残留 0、无单行 `第X章` 残片）；评估前后对比表写进 SPEC 验收记录并如实标注空值题。
- 指标口径提醒：Ragas `context_precision` 只用「问题 + GT + 每条上下文」判 0/1 后按名次算 AP，**不看答案**；答案长度/扩写影响的是 `answer_correctness` / `answer_relevancy`。只覆盖 GT 一部分的上下文基本判 0，所以“总览/列举”类问题需要目录/序言类能一次给全的块排前面。诊断 Ragas 低分先拆“召回（哪些块、什么名次）”与“答案（是否扩写、是否编造）”，再定改 prompt / 改重排 / 修切片。
- **评估对比必须同题集**（M2A 验收教训，D25）：`query_confirm` 的 `content_type` 抽取有抖动，会让不同轮次的“有效题”（context 非空）题号不同（M2A 旧轮缺 Q8、新轮缺 Q7）。两次“各 9 条有效均值”不可直接比；必须按共同有效题集算均值并在表里注明题号，空值题单独列出。单题 `context_precision` 复算波动可达 ±0.15，不要据单题小幅变化下结论。
- **prompt 规则要可验证、要防过度压缩**（M2A 验收教训，D25）：只写“按题型裁剪”LLM 未必遵守（Q6 三块仍展开），需硬措辞（“这三节正文只允许出现‘暂无’两个字”）+ 输出前自检句；同时“≤500 字”会把列举型要点压掉（Q5 correctness 0.9004→0.6259），列举型/事实型应以“列全参考内容中的要点”为先并放宽字数。答案里出现参考内容没有的事实（如问“说谎”却写“3—7 岁认知发展”）会直接把 faithfulness 打到 0.125，必须显式禁止补写。
- **过滤条件与文档级标签的冲突**（M2A 验收教训，D25）：`content_type` 是文档级精确匹配（不并入「通用」），LLM 一旦推断出 `育儿建议`，整本 `知识科普` 的书就被筛掉 → 0 命中走 `no_result_fallback`；`age_group`/`problem_type` 因并入「通用」不易误杀。因此 `content_type` 默认应为 null，且检索 0 命中时要有去 `content_type` 的降级重查（M2B）。

## 22. 过滤降级与答案裁剪（M2B SPEC 审核沉淀）

- `query_confirm.prompt` v1.1 抽取策略：`content_type` **默认一律 null**，只有用户明确点名内容形态才填（“育儿建议清单/建议清单”→育儿建议、“专家文章/文章”→专家文章、“亲子案例/案例”→亲子案例、“沟通话术/话术”→沟通话术、“知识科普/科普”→知识科普）；“教养建议/教育方法/怎么引导/为什么/书中提出”等主题词**禁止**推断 `content_type`。`problem_type` 仍允许场景推断（并入「通用」不易误杀），但“书中/分为哪几类/有哪些教养建议/有什么特点”等总览列举类一律 null；`age_group` 规则不变。第 1/2/3 条与输出 JSON 格式逐字保留，只重写第 4 条；占位符仍只有 `{history_text}`/`{query}`，字面大括号双写。
- 检索 0 命中降级（`utils/clients/milvus_utils.py::hybrid_search_with_filter_fallback`）：`build_filter_expr(filters)` 查一次 → 命中非空直接返回；空且 `filters.content_type` 非空 → `relaxed = dict(filters); relaxed["content_type"] = None`，**用同一份 dense/sparse 重查 1 次**（不重新向量化），`logger.warning` 记“过滤降级：… expr=… → …”、`logger.info` 记“过滤降级后命中 N 条”；空且无 `content_type` → 只 warning“混合检索无结果”，返回 `[]`。最多重查 1 次、不递归、不对 `age_group`/`problem_type` 降级、不改入参、不写 state；仍空由原 `no_result_fallback` 兜底。配套抽出 `_parse_search_hits`（entity 拷贝、chunk_id 兜底、score float、part int 兜底 1）与 `_search_and_parse`（`norm_score=True`、`HYBRID_WEIGHTS`、`CHUNK_OUTPUT_FIELDS`），行为与原两节点解析一致。
- 两路检索节点只改 `select_chunks_in_milvus` 内部：向量化 1 次 → 调降级函数 → 保留“普通混合检索命中 N 条”/“HyDE 混合检索命中 N 条”日志；删除节点内重复的检索/解析代码与不再使用的 import；`@node_log`、7 步 TODO、`@step_log` 名、HyDE 文本拼接与失败置空、并行分支只返回本路字段 dict 全部保留。
- `answer_out.prompt` v1.2 硬化（承接 M2A 用例 3 失败与 Q4/Q5 过压缩）：列举型/事实型【方法建议】【沟通话术】【注意事项】三节正文**只允许出现“暂无”两个字**（不得有条目/句子/编号/引号话术）；【详细解释】列全参考内容中每一个并列条目、每条 ≤30 字、不为省字数省略；列举型/事实型字数放宽 ≤700（一般仍 ≤500）；不用“全部/共 X 条”穷尽表述（上下文缺条目时不声称列全）；禁止补写年龄段/发展阶段/原因解释等参考内容外事实，主题不符写“知识库中暂未找到……”其余四节“暂无”；**输出前自检三条**（三节是否只有“暂无”、有无参考外事实、并列条目是否列全）。五段标题与 `{context}`/`{history}`/`{question}` 三占位符不变。
- 边界（M2B 明确不做）：不改重排阈值/`RETRIEVAL_TOP_K`/RRF 权重、不改图结构与 state、不重导文档、不改 `eval.py`/`qa.csv`；Q6“奖罚分明”`#0065/#0066` 在库但未进 RRF 前 10 属召回/排序问题，另批调参。评估重跑前备份 `eval/qa_result_before_m2b.csv`，目标 10 题 context 全部非空，均值按共同有效题集并注明空值题号。

## 23. 项目收尾与最终评估（沉淀）

- 收尾交付：根目录 `README.md`（功能特性、架构、目录结构、快速开始、接口一览、库内文档、评估摘要、文档地图、已知限制）+ `docs/04-评估报告-Ragas.md`（方法、三轮迭代与空值题、同题集均值、逐题明细、噪声说明、复现步骤、结论）；README 中只写 `.env` 变量名与分组，不出现真实 Key/密码。
- 评估留痕：每轮重跑前备份 `eval/qa_result_before_<tag>.csv`（`_before_ac` = M2A 前、`_before_m2b` = M2A 后），最终轮为 `eval/qa_result.csv`；报告必须写清每轮有效题号与空值题（初始缺 Q8、M2A 缺 Q7、M2B 全有值），跨轮比较只取共同题集。
- 最终基线（共同 8 题 Q1–Q6/Q9/Q10，初始→M2A→M2B）：faithfulness 0.9527→0.8601→0.9861、answer_relevancy 0.8026→0.7836→0.7059、context_precision 0.6876→0.6580→0.8255、context_recall 0.8125→0.8125→0.9375、answer_correctness 0.5738→0.6701→0.7532；M2B 全量 10 题均值 0.9436/0.7166/0.8604/0.9250/0.7328。
- 噪声判定：`answer_relevancy=0.0` 且答案正常（Q3）按单指标异常处理；答案与上下文几乎不变而 correctness 变动（Q2）按 LLM 判定抖动处理；多召回使答案完整但 AP 排位下降导致 precision 降（Q6）按口径效应处理——都不要据此改 prompt/切片；结论以下一档数据（同题集均值 + 重点题逐条复核）为准。
- 已知遗留（后续优化入口）：小测试/分数阐释问卷类切片（`#0144` 等）进入上下文稀释要点；重排阈值/召回数量未调参（Q1 0.2917、Q6 0.3595 precision 偏低）；混合问句题型边界（Q7“为什么…怎么做”三节写“暂无”）。

## 变更记录

- 2026-12-28 v0.1 初稿（阶段 1 概要设计产出，待审核）
- 2026-12-28 v0.2 审核通过：合入 D1–D8（LLM 百炼 qwen-flash、MCP 默认关闭、VLM 图片摘要启用、content.html 只读页、集合名 `parenting_chunks`/`parenting_docs`、枚举兜底、内存任务状态、高风险固定话术）；新增 §11 枚举兜底、§12 安全兜底、§13 任务状态与内容浏览；SSE final 增加 `intent`/`sources`；Mongo 集合统一 `chat_history`
- 2026-12-28 v0.3 M1 验收沉淀：§4 补“`.env` 只在 `common/config/__init__.py` 统一加载”；§5 补“prompt 字面大括号双写”；新增 §15 服务入口 `sys.path`、§16 BGE-M3 向量化（FlagEmbedding 适配、1024 维校验、sparse key 转 int）；§14 自检清单补“验收记录不得虚报/入口/配置加载/prompt 大括号”三条（对应 D12–D16）
- 2026-12-28 v0.4 M2 验收沉淀：§5/§12 补第三个固定话术 `no_result_fallback.prompt`（检索全空不调 LLM）；§6 补“LangGraph 并行分支节点只返回本路字段部分 dict，不返回完整 state”；§8 补 `progress` 兼容事件与兜底话术一次性推 delta；§14 自检清单补并行返回与固定话术两条；新增 §17 检索问答链路（检索图、query_service 8001、FlagReranker `devices` 与降级覆盖范围、Mongo 历史常量、chat.html 防 XSS）（D17）
- 2026-12-29 v0.5 M3 验收沉淀：§14 自检清单补 `escape_milvus_string` / 不泄露向量字段 / 参数越界纠正与非法枚举空结果两条（D19）；新增 §18 内容浏览链路（字段白名单常量、三个只读 Milvus 函数、7 个纯函数与 3 路由、`content_constants` 不新增依赖、`content.html` 交互与防 XSS、单文档时换页用例如实标注）（D20）
- 2026-12-29 v0.6 M1 用例 2 补验沉淀：新增 §19 带图 PDF 导入与 MinerU 上限（200 页限制与节选法、`node_md_img` 全链路证据点、失败任务 running_tasks 残留为已知展示小瑕疵、运行产物不提交）（D21）
- 2026-12-29 v0.7 M1A 验收沉淀：§14 自检补“切分阈值走 config/钳制、合并后下游不感知 parts/”一条；新增 §20 大 PDF 切分导入（触发与上限、顶层书签切点算法、逐片解析与重试/超时、合并与图片去重改名、失败原子性、pypdf 与两个环境变量、验收证据点与单测要点）（D22/D23）
- 2026-12-29 v0.8 M2A SPEC 审核沉淀：§14 自检补“答案类 prompt 保留五段+3 占位符 / 切片纯函数插桩位置与 chunk_id 连续”一条；新增 §21 答案精细度与切片修复（answer_out v1.1 规则、标题归一化、章标题残片过滤、重导与评估留痕、Ragas 指标口径提醒）（D24）
- 2026-12-29 v0.9 M2A 部分通过验收沉淀：§21 补“评估对比必须同题集 / prompt 规则要可验证且防过度压缩 / content_type 文档级精确匹配易整本筛掉”三条教训；§14 自检补“同题集均值对比 + 答案不得出现参考内容外事实”一条（D25）
- 2026-12-29 v1.0 M2B SPEC 审核沉淀：新增 §22 过滤降级与答案裁剪（query_confirm v1.1 抽取策略、hybrid_search_with_filter_fallback 降级规则与两个辅助函数、两节点改造边界、answer_out v1.2 硬化与自检、本批不做清单）；§14 自检补“降级只在 milvus_utils 内做/最多 1 次/复用向量/content_type 默认 null”一条（D26）
- 2026-12-29 v1.1 M2B 部分通过验收与项目收尾沉淀：新增 §23 项目收尾与最终评估（README/评估报告交付、评估留痕与空值题、最终基线数字、噪声判定口径、已知遗留）；§14 不变（D27）
