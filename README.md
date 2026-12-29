# 育儿知识库（parenting_brain）

面向家长端的家庭教育育儿助手知识库：**内容导入 → 条件检索/案例检索 → 知识问答（多轮 / 流式 / 历史） → 内容只读浏览**，并提供 Ragas 评估脚本量化检索问答质量。

- 语言/框架：Python 3.12 + uv、FastAPI、LangGraph
- 数据与模型：Milvus（向量/标量）、MinIO（原文件与图片）、MongoDB（对话历史）、BGE-M3（本地向量化）、bge-reranker-large（本地重排）、MinerU（PDF 解析）、百炼 qwen-flash（运行期 LLM）/ qwen3-vl-plus（图片摘要）
- 评估：Ragas 0.4.4（faithfulness / answer_relevancy / context_precision / context_recall / answer_correctness）

> 当前状态（2026-12-29）：M1 内容导入、M1A 大 PDF 切分导入、M2 检索问答、M3 内容浏览、M2A 答案精细度与切片修复、M2B 过滤降级与答案裁剪均已完成并验收（M2A、M2B 为部分通过，已知问题见各自 SPEC 验收结论）。库内 3 篇文档 / 303 条切片。

---

## 1. 功能特性

| 能力 | 说明 |
|---|---|
| PDF 导入 | `POST /upload` 上传 PDF → 异步任务：MinerU 解析为 Markdown → VLM 图片摘要 → 按标题切分 → BGE-M3 向量化 → 抽取元数据（年龄段/问题类型/内容类型）→ 写入 Milvus / MinIO；同 `file_title` 重导幂等（先删后插）；任务状态在内存，重启丢失（D7） |
| 大 PDF 自动切分（M1A） | 单文件超过 MinerU 200 页上限时按 PDF 顶层书签自动切分，逐片解析、单次重试，合并 Markdown 与图片（同名同内容去重、同名不同内容改名），下游节点无感知；总页数上限 2000 |
| 检索问答（M2） | `POST /query`（非流式）/ `GET /stream/{session_id}`（SSE：`ready/progress/delta/final/error`）：意图确认与条件抽取 → 普通混合检索 ∥ HyDE 混合检索 → RRF 融合 → 重排（断崖阈值动态 TopK）→ 五段式答案（【详细解释】【方法建议】【沟通话术】【注意事项】【参考来源】） |
| 过滤降级（M2B） | `content_type` 默认不抽取（仅用户明确点名内容形态才填）；带 `content_type` 的过滤 0 命中时，自动去掉 `content_type` 复用同一份向量重查 1 次（日志留痕，不改 state） |
| 安全兜底 | 高风险（自伤/虐待/性侵/急症）与非育儿问题固定话术短路，不检索、不调 LLM、仍写历史；检索全空时用 `no_result_fallback` 固定话术 |
| 内容浏览（M3） | `GET /content.html` 只读页 + `GET /contents`（分页/筛选/排序）与 `GET /contents/{doc_id}`（文档元数据 + 切片列表）；字段白名单，不返回向量与敏感字段 |
| 对话历史 | `GET /history/{session_id}`，MongoDB `parenting_kb.chat_history` |
| 评估（M4） | `eval/eval.py` 读取 `eval/qa.csv` 10 题 → 走检索问答图 → 用 Ragas 5 指标打分 → 写 `eval/qa_result.csv`；三轮结果见 `docs/04-评估报告-Ragas.md` |

---

## 2. 系统架构（文字版）

```text
【导入链路 :8000】  api/file_import_service.py  →  processor/import_processor（LangGraph 串行图）
  PDF ──> MinerU 解析（大 PDF 先切分/逐片解析/合并）
      ──> 图片摘要（VLM image_summary.prompt）
      ──> 标题切分 + 标题归一化 + 章标题残片过滤（node_document_split）
      ──> 元数据抽取（metadata_extract.prompt） ──> BGE-M3 向量化
      ──> MinIO（原文件/图片） + Milvus（parenting_chunks / parenting_docs）

【检索问答 :8001】  api/query_service.py  →  processor/query_processor（LangGraph 并行图）
  问题 ──> node_query_confirm（query_confirm.prompt：意图/风险/改写/过滤条件）
        ├─(高风险/非育儿)─> 固定话术短路（safety_fallback / out_of_scope_fallback）
        └─> 并行：node_search_embedding（普通混合检索）
                   node_search_embedding_hyde（HyDE 假设回答 + 混合检索）
               任一路 0 命中且带 content_type ──> 去 content_type 降级重查 1 次
            ──> node_rrf（RRF 融合） ──> node_rerank（bge-reranker 重排 + 断崖阈值）
            ──> 全空：no_result_fallback 固定话术
            ──> node_answer_output（answer_out.prompt 五段式答案；支持多轮历史、SSE 流式、图片透传）

【内容浏览 :8001】  /content.html → /contents（列表：分页/筛选/排序）→ /contents/{doc_id}（文档 + 切片）

【评估】 eval/eval.py → query_app.invoke 取 reranked_docs 文本作 context → Ragas 5 指标 → eval/qa_result.csv
```

---

## 3. 目录结构

```text
parenting_brain/
├── api/                         # FastAPI 入口
│   ├── file_import_service.py   # 导入服务 :8000
│   └── query_service.py         # 检索问答 + 内容浏览服务 :8001
├── common/
│   ├── config/                  # 各组件配置（统一从 .env 读取）
│   ├── constants/               # 枚举、检索/内容常量、字段白名单
│   ├── logging/                 # loguru 日志封装
│   └── prompt/                  # *.prompt 提示词（load_prompt 渲染）
├── processor/
│   ├── import_processor/        # 导入 LangGraph 图与节点
│   └── query_processor/         # 检索问答 LangGraph 图与节点
├── page/                        # import.html / chat.html / content.html
├── utils/                       # Milvus/MinIO/Mongo 客户端、LLM/Embedding/Reranker、PDF 切分、提示词加载
├── eval/                        # qa.csv（10 题）、eval.py、qa_result*.csv（评估产物）
├── doc/                         # 待导入 PDF 素材
├── docs/                        # 需求、概要设计、数据对象设计、各模块 SPEC、决策记录、评估报告
├── logs/  output/               # 运行日志与导入产物（已 .gitignore）
├── CLAUDE.md                    # 项目记忆（强制工作流、关键约定速查）
└── README.md
```

---

## 4. 快速开始

### 4.1 环境要求

- Python 3.12 + [uv](https://docs.astral.sh/uv/)（依赖与镜像源见 `pyproject.toml`）
- 中间件（本项目通过虚拟机 `192.168.74.129` 提供）：
  - Milvus `http://192.168.74.129:19530`（健康检查 `:9091/healthz`）
  - MinIO `192.168.74.129:9000`
  - MongoDB `mongodb://192.168.74.129:27017`（库 `parenting_kb`）
- 本地模型：BGE-M3 目录、bge-reranker-large 目录（路径写在 `.env`）
- 外部服务：百炼（OpenAI 兼容接口，`LLM_DEFAULT_MODEL=qwen-flash`、`VL_MODEL=qwen3-vl-plus`）、MinerU 在线 API（Token）
- 主机连虚拟机时若开了系统代理，需关闭代理或把 `192.168.74.129,localhost,127.0.0.1` 加入 `NO_PROXY`
- 详细部署与冒烟步骤见 `docs/00-环境部署手册.md`

### 4.2 安装与配置

```bash
cd parenting_brain
uv sync                                 # 同步依赖（.venv）
cp .env.example .env                    # 按实际填写 Key/路径；.env 不入库
```

`.env` 主要变量分组：LLM/VLM（`OPENAI_BASE_URL`/`OPENAI_API_KEY`/`LLM_DEFAULT_MODEL`/`VL_MODEL`）、MinerU（`MINERU_API_TOKEN`/`MINERU_BASE_URL`、`MINERU_MAX_PAGES_PER_PART`、`PDF_MAX_TOTAL_PAGES`）、MinIO（`MINIO_*`）、BGE-M3（`BGE_M3_PATH`/`BGE_DEVICE`/`BGE_FP16`）、Milvus（`MILVUS_URL`/`CHUNKS_COLLECTION`/`DOCS_COLLECTION`）、Mongo（`MONGO_URL`/`MONGO_DB_NAME`）、Rerank（`BGE_RERANKER_LARGE`/`BGE_RERANKER_DEVICE`）、开关（`WEB_SEARCH_ENABLED=false`）、日志（`LOG_*`）。

### 4.3 启动服务（Windows，项目根目录）

```bash
# 导入服务 :8000（页面 http://127.0.0.1:8000/import.html）
uv run .venv/Scripts/python.exe api/file_import_service.py

# 检索问答与内容浏览 :8001（聊天 http://127.0.0.1:8001/chat.html ，内容浏览 http://127.0.0.1:8001/content.html）
uv run .venv/Scripts/python.exe api/query_service.py

# Ragas 评估（约 8–13 分钟，读写 eval/qa.csv → eval/qa_result.csv）
uv run python eval/eval.py
```

> 首次启动 8001 会加载本地 BGE-M3 / bge-reranker（CPU 模式较慢，需耐心等待 `/health` 返回）。

### 4.4 导入一个 PDF

浏览器打开 `http://127.0.0.1:8000/import.html` 上传即可；或接口调用：

```bash
# 1) 上传（multipart 字段名 file），返回 task_id
curl -F "file=@doc/儿童性格心理学_节选.pdf" http://127.0.0.1:8000/upload
# 2) 轮询任务状态至 completed / failed
curl http://127.0.0.1:8000/status/<task_id>
```

大 PDF（>200 页）会自动切分逐片解析；整本《儿童性格心理学》（300 页）约 10–11 分钟。

### 4.5 提问示例

```bash
# 非流式
curl -X POST http://127.0.0.1:8001/query \
  -H "Content-Type: application/json" \
  -d "{\"query\":\"面对表现型孩子有哪些教养建议？\",\"is_stream\":false}"
# 流式（SSE，先 /query is_stream=true 拿 session_id，再用 EventSource 连 /stream/{session_id}）
curl -N http://127.0.0.1:8001/stream/<session_id>
# 历史
curl http://127.0.0.1:8001/history/<session_id>
```

---

## 5. 接口一览

**导入服务（:8000）**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/import`、`/import.html` | 导入页面 |
| POST | `/upload` | 上传 PDF，创建异步导入任务，返回 `task_id` |
| GET | `/status/{task_id}` | 查询任务状态（`pending/running/completed/failed` 与阶段信息） |

**检索问答与内容浏览服务（:8001）**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/chat.html`、`/health` | 聊天页面、健康检查 |
| POST | `/query` | 检索问答（`is_stream=false` 直接返回答案；`true` 建立会话并返回 `session_id`） |
| GET | `/stream/{session_id}` | SSE 流：`ready / progress / delta / final / error` |
| GET | `/history/{session_id}` | 会话历史 |
| GET | `/content.html` | 内容浏览页（只读） |
| GET | `/contents` | 文档列表：支持 `page`/`page_size`（越界自动纠正）、筛选、排序 |
| GET | `/contents/{doc_id}` | 文档详情（元数据 + 切片列表，`doc_id` 即 `file_title`） |

**数据存储**

- Milvus：`parenting_chunks`（切片、向量、标题层级、元数据）、`parenting_docs`（文档级元数据、`chunk_count`）
- MinIO：桶取 `MINIO_BUCKET_NAME`，保存原文件与 `images/` 图片
- MongoDB：`parenting_kb.chat_history`（按 `session_id` 存对话）

**当前库内文档（2026-12-29）**

| doc_id | 切片数 | content_type | age_group | problem_type |
|---|---|---|---|---|
| 儿童性格心理学 | 288 | 知识科普 | 通用 | 通用 |
| 儿童性格心理学_节选 | 6 | 知识科普 | 3-6岁 | 通用 |
| 孩子发脾气时的家庭应对方法 | 9 | 育儿建议 | 通用 | 情绪管理 |

---

## 6. 评估结果摘要（详见 `docs/04-评估报告-Ragas.md`）

评估集 `eval/qa.csv` 10 题（4 种性格类型/特点、教养建议、3 个咨询型、任性、说谎），LLM 与 Embedding 复用项目工具（百炼 qwen-flash + BGE-M3），`context` 取重排后的 `reranked_docs` 文本。

三轮演进（共同有效 8 题 Q1–Q6/Q9/Q10 均值，题号对齐后可横向比较）：

| 指标 | 初始（M2A 前） | M2A 后 | M2B 后（最终） |
|---|---|---|---|
| faithfulness | 0.9527 | 0.8601 | **0.9861** |
| answer_relevancy | 0.8026 | 0.7836 | 0.7059 |
| context_precision | 0.6876 | 0.6580 | **0.8255** |
| context_recall | 0.8125 | 0.8125 | **0.9375** |
| answer_correctness | 0.5738 | 0.6701 | **0.7532** |

- M2B 后 10 题全部有值；全量 10 题均值：faithfulness 0.9436、answer_relevancy 0.7166、context_precision 0.8604、context_recall 0.9250、answer_correctness 0.7328。
- 关键提升：Q1 correctness 0.3927→0.9121（641→218 字）；Q6 0.2955→0.8170；Q9 0.3594→0.8646；Q10 faithfulness 0.125→1.0。
- 口径提醒：`context_precision` 只看问题 + 标准答案 + 每条上下文（不看答案）；单题与 LLM 判定存在噪声，结论以同题集均值与重点题为准。

---

## 7. 文档地图

| 文档 | 内容 |
|---|---|
| `docs/requirements/需求说明.md` | 原始需求 |
| `docs/01-概要设计总纲.md` | 概要设计总纲 |
| `docs/02-数据对象设计.md` | 数据对象、字段、枚举、集合结构 |
| `docs/00-环境部署手册.md` | 环境部署与冒烟验收 |
| `docs/00-决策记录.md` | 决策记录 D1–D27 |
| `docs/03-SPEC-M1-内容导入链路.md` | PDF 导入链路 SPEC 与验收 |
| `docs/03-SPEC-M1A-大PDF切分导入.md` | 大 PDF 切分→逐片解析→合并 |
| `docs/03-SPEC-M2-检索问答链路.md` | 检索问答链路 SPEC 与验收 |
| `docs/03-SPEC-M2A-答案精细度与切片修复.md` | 答案预设规则 + 切片标题归一化/残片过滤 + 重导 |
| `docs/03-SPEC-M2B-过滤降级与答案裁剪.md` | `content_type` 抽取约束 + 0 命中降级 + 答案裁剪硬化 |
| `docs/03-SPEC-M3-内容浏览链路.md` | 内容只读浏览 SPEC 与验收 |
| `docs/04-评估报告-Ragas.md` | 最终评估报告（三阶段对比、逐题表、噪声说明、复现步骤） |
| `CLAUDE.md` | 项目记忆与开发约定入口 |
| `.claude/skills/dev-conventions/SKILL.md` | 开发规范（v1.1） |

---

## 8. 已知限制与后续方向

1. **小测试问卷类切片混入上下文**：如 `#0144`（亲切型小测试）、各类型“分数阐释/小测试”块进入检索上下文，稀释要点；可在数据层过滤/降权后重导（需新 SPEC）。
2. **重排阈值与召回数量未调参**：总览/列举类问题（Q1 `context_precision` 0.2917、Q6 0.3595）单块难覆盖全部 GT；Q6 曾漏“奖罚分明”（`#0065/#0066` 未进 RRF 前 10，M2B 轮已自然进入）。
3. **答案题型边界**：含“为什么……应该怎么做”的混合问句可能被判为事实型，做法并入【详细解释】、三节写“暂无”（Q7）。
4. **导入任务状态在内存**：服务重启后任务状态丢失；失败任务可能残留 `running_tasks` 展示项（不影响数据）。
5. **MinerU 单文件 200 页上限**：超限走 M1A 自动切分；仍要求总页数 ≤2000。
6. **联网搜索 MCP**：MVP 默认关闭（`WEB_SEARCH_ENABLED=false`）。
7. **外部依赖**：运行需虚拟机中间件与百炼/MinerU 可用；离线环境无法完成导入与问答。

---

## 9. 开发约定（摘要）

- 每次只做一个模块：先写 SPEC → 审核冻结 → 实现 → 逐条验收 → 小步提交；新增约定沉淀到 `.claude/skills/dev-conventions/SKILL.md`。
- 配置统一走 `common/config/*_config.py` + `.env`，禁止硬编码；`.env` 只在 `common/config/__init__.py` 统一加载。
- 提示词放 `common/prompt/*.prompt`，用 `load_prompt()` 渲染，字面 JSON 大括号双写。
- LangGraph 并行分支节点只返回本路字段的部分 dict；节点保留 `@node_log` + 7 步 TODO，子步骤 `@step_log`；禁止 `print`，日志走 `common.logging.logger`。
- 验收记录如实回填：mock 标「部分验证（mock）」，未执行标「待执行（未验证）」。
