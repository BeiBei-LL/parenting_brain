# 育儿知识库（parenting_brain）— 项目记忆

## 一句话
面向家长端的家庭教育育儿助手知识库：内容导入 → 条件检索/案例检索 → 知识问答（多轮 / 流式 / 历史）。

## 设计文档地图
- 需求：`docs/requirements/需求说明.md`
- 环境部署：`docs/00-环境部署手册.md`（阶段 2.5：uv/依赖/中间件/模型/`.env`/冒烟验收）
- 决策记录：`docs/00-决策记录.md`（D1–D27 已确认）
- 项目说明：`README.md`（功能特性/架构/快速开始/接口/评估摘要/已知限制/文档地图）
- 最终评估报告：`docs/04-评估报告-Ragas.md`（三阶段同题集对比、逐题明细、噪声说明、复现步骤）
- 概要设计总纲：`docs/01-概要设计总纲.md`（v1.0 已审核）
- 数据对象设计：`docs/02-数据对象设计.md`（v1.0 已审核；§9 已补 `no_result_fallback.prompt`）
- 模块 SPEC：`docs/03-SPEC-M1-内容导入链路.md`（v1.0 已审核、**M1 已实现**：用例 1/2/3/4/6/7 通过，用例 5 部分 mock 验证；用例 2 于 2026-12-29 用 6 页含图节选 PDF 补跑通过，MinerU 在线 API 单文件上限 200 页）；`docs/03-SPEC-M2-检索问答链路.md`（**v1.0 已审核冻结、M2 已实现**：用例 1/2/3/4/5/6/9/10 通过，用例 7/8 部分验证（mock））；`docs/03-SPEC-M3-内容浏览链路.md`（**v1.0 已审核冻结、M3 已实现**：用例 1/2/3/4/5/6/8/9/10 通过，用例 7 部分验证（mock）；下一步 M4 可选评估（Ragas）或项目收尾）；`docs/03-SPEC-M1A-大PDF切分导入.md`（**v1.0 已审核冻结、M1A 已实现**：用例 1/2/3/5/6/7/8/9/10 通过，用例 4 部分验证（mock）；大 PDF 自动切分→逐片 MinerU→合并，下游无感知；库内现有 3 篇文档 / 304 条切片）；`docs/03-SPEC-M2A-答案精细度与切片修复.md`（**v1.0 已实现、部分通过验收**（D24/D25）：12 条用例 11 通过、用例 3（Q6 列举型）失败；切片标题归一化 + 残片过滤 + 整本重导已完成，库内 288 条连续切片；`answer_out.prompt` v1.1 使 Q1 correctness 0.3927→0.9682，但列举型三块未写“暂无”、Q4/Q5 过度压缩；已知问题转 M2B）；`docs/03-SPEC-M2B-过滤降级与答案裁剪.md`（**v1.0 已实现、部分通过验收**（D26/D27）：13 条用例 12 通过、用例 9（Q1/Q5 事实型）失败，用例 4 部分验证（mock）；用例 9 失败为 Q5 缺断言要点“害怕被批评/做事节奏慢”（两点在上下文 `#0144` 小测试问卷内，GT 不含，属断言口径过严 + 问卷切片混入上下文；Q5 correctness 反升 0.6259→0.7150）；最终轮评估 10 题全部有值，共同 8 题 Q1–Q6/Q9/Q10：faithfulness 0.8601→0.9861、answer_relevancy 0.7836→0.7059（Q3 单指标异常）、context_precision 0.6580→0.8255、context_recall 0.8125→0.9375、answer_correctness 0.6701→0.7532；已知问题：问卷类切片（`#0144`）混入上下文、重排阈值未调参、Q7 题型边界；项目已收尾）
- 项目状态（2026-12-29）：M1/M1A/M2/M3/M2A/M2B 全部实现并验收，项目收尾完成（README + 评估报告）；库内 3 篇 / 303 条切片；后续可选优化：问卷类切片过滤后重导、重排阈值/召回数量调参
- 参照项目（只读）：`D:\Project\project_01\shopkeeper_brain`

## 强制工作流（必须遵守）
1. 先「聊 + 学」：先讲解/反问澄清，再进入 Plan 模式出计划；**我批准计划后才能写文件**。
2. **写第一行业务代码前，先按 `docs/00-环境部署手册.md` 完成阶段 2.5 环境部署与 §8 冒烟验收**；缺依赖用 `uv add`，并同步 `pyproject.toml`、手册 §1 表、`dev-conventions` 变更记录。
3. 每次只做一个模块：先 SPEC（用 `spec-writer` skill）→ 我审核 → 写代码 → 运行验收 → 小步提交。
4. 写代码前先读 `.claude/skills/dev-conventions/SKILL.md`；写 SPEC 前先读 `.claude/skills/spec-writer/SKILL.md`。
5. 不要擅自改动我已审核过的文档和规范；需要改动先说明原因并等我确认。
6. 每完成一个模块：如有新约定，更新 `dev-conventions` skill 并在变更记录里记一笔；SPEC 末尾「验收记录」按实际执行结果回填——未真实执行的只能写「待执行（未验证）」，mock 的写「部分验证（mock）」，不得写「通过」。

## 常用命令（Windows，项目根目录）
```bash
# 导入服务 :8000（入口文件顶部已含 sys.path 头部；也可用 -m api.file_import_service）
uv run .venv/Scripts/python.exe api/file_import_service.py
# 检索服务 :8001
uv run .venv/Scripts/python.exe api/query_service.py
# Ragas 评估（10 题，读写 eval/qa.csv → eval/qa_result.csv）
uv run python eval/eval.py
```

## 关键约定速查
- 语言/框架：Python 3.12 + FastAPI + LangGraph + Milvus + MinIO + MongoDB + BGE-M3 + bge-reranker + MinerU + SSE
- 运行期 LLM：百炼 qwen-flash（`.env` 现有配置）；VLM 图片摘要 `node_md_img` MVP 启用；MCP 联网搜索 MVP 关闭（`WEB_SEARCH_ENABLED=false`）
- 集合：Milvus `parenting_chunks` / `parenting_docs`；MongoDB `parenting_kb.chat_history`；MinIO bucket 取 `MINIO_BUCKET_NAME`
- 页面：`import.html`（8000）、`chat.html` + `content.html` 只读浏览（8001）
- 枚举：`common/constants/enums.py`；非法/缺失 → `其他`，跨范围 → `通用`；过滤具体值自动并入 `通用`
- 高风险（自伤/虐待/性侵/急症）与非育儿 → 固定话术短路，不检索、不让 LLM 生成；话术在 `common/prompt/safety_fallback.prompt` / `out_of_scope_fallback.prompt`；检索全空时也不调 LLM，用 `no_result_fallback.prompt`（M2，D17/Q6/Q7）
- 导入任务状态仅内存（重启丢失可接受，D7）
- 配置全走 `common/config/*_config.py` + `.env`，禁止硬编码；`.env` 只在 `common/config/__init__.py` 统一 `load_dotenv(PROJECT_ROOT / ".env")`，其他 config 不重复调用
- `api/*.py` 入口顶部（业务 import 前）加 `sys.path.insert(0, str(Path(__file__).resolve().parents[1]))`，保证直接 `python api/xxx.py` 可运行
- BGE-M3 向量化用 `FlagEmbedding.BGEM3FlagModel`（返回 `{"dense":[...],"sparse":[...]}`，dense 1024 维校验，sparse key 转 int）；不用 `pymilvus.model`
- 提示词 `common/prompt/*.prompt` 中字面 JSON 示例的大括号要双写 `{{ }}`（`load_prompt` 用 `str.format`）
- 依赖由 `uv` 管理（`pyproject.toml` + `uv.lock`，清华源）；运行环境与冒烟见 `docs/00-环境部署手册.md`；环境统一在阶段 2.5 完成，之后每模块增量 `uv add`
- 节点：`@node_log` + 7 步 TODO；子步骤 `@step_log`；**LangGraph 并行分支节点只返回本路字段的部分 dict（如 `{"embedding_chunks": chunks}`），不能返回完整 state**，串行节点可原地修改并返回 state（M2 沉淀）
- 检索问答：`api/query_service.py`（8001）；`chat.html` 原生 HTML，`EventSource` 监听 `ready/progress/delta/final/error`，文本一律 `textContent` 写入防 XSS
- 提示词：`common/prompt/*.prompt` + `load_prompt()`
- 目录：`api/ common/ processor/ utils/ page/ doc/ docs/ .claude/`
