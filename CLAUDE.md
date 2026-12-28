# 育儿知识库（parenting_brain）— 项目记忆

## 一句话
面向家长端的家庭教育育儿助手知识库：内容导入 → 条件检索/案例检索 → 知识问答（多轮 / 流式 / 历史）。

## 设计文档地图
- 需求：`docs/requirements/需求说明.md`
- 决策记录：`docs/00-决策记录.md`（D1–D8 已确认）
- 概要设计总纲：`docs/01-概要设计总纲.md`（v1.0 已审核）
- 数据对象设计：`docs/02-数据对象设计.md`（v1.0 已审核）
- 模块 SPEC：`docs/03-SPEC-M1-内容导入链路.md`（v0.1 待审核；审核后按它写代码）
- 参照项目（只读）：`D:\Project\project_01\shopkeeper_brain`

## 强制工作流（必须遵守）
1. 先「聊 + 学」：先讲解/反问澄清，再进入 Plan 模式出计划；**我批准计划后才能写文件**。
2. 每次只做一个模块：先 SPEC（用 `spec-writer` skill）→ 我审核 → 写代码 → 运行验收 → 小步提交。
3. 写代码前先读 `.claude/skills/dev-conventions/SKILL.md`；写 SPEC 前先读 `.claude/skills/spec-writer/SKILL.md`。
4. 不要擅自改动我已审核过的文档和规范；需要改动先说明原因并等我确认。
5. 每完成一个模块：如有新约定，更新 `dev-conventions` skill 并在变更记录里记一笔。

## 常用命令（Windows，项目根目录）
```bash
# 导入服务 :8000
uv run .venv/Scripts/python.exe api/file_import_service.py
# 检索服务 :8001
uv run .venv/Scripts/python.exe api/query_service.py
# Ragas 评估（可选）
uv run .venv/Scripts/python.exe api/test.py
```

## 关键约定速查
- 语言/框架：Python 3.12 + FastAPI + LangGraph + Milvus + MinIO + MongoDB + BGE-M3 + bge-reranker + MinerU + SSE
- 运行期 LLM：百炼 qwen-flash（`.env` 现有配置）；VLM 图片摘要 `node_md_img` MVP 启用；MCP 联网搜索 MVP 关闭（`WEB_SEARCH_ENABLED=false`）
- 集合：Milvus `parenting_chunks` / `parenting_docs`；MongoDB `parenting_kb.chat_history`；MinIO bucket 取 `MINIO_BUCKET_NAME`
- 页面：`import.html`（8000）、`chat.html` + `content.html` 只读浏览（8001）
- 枚举：`common/constants/enums.py`；非法/缺失 → `其他`，跨范围 → `通用`；过滤具体值自动并入 `通用`
- 高风险（自伤/虐待/性侵/急症）与非育儿 → 固定话术短路，不检索、不让 LLM 生成；话术在 `common/prompt/safety_fallback.prompt` / `out_of_scope_fallback.prompt`
- 导入任务状态仅内存（重启丢失可接受，D7）
- 配置全走 `common/config/*_config.py` + `.env`，禁止硬编码
- 节点：`@node_log` + 7 步 TODO；子步骤 `@step_log`
- 提示词：`common/prompt/*.prompt` + `load_prompt()`
- 目录：`api/ common/ processor/ utils/ page/ doc/ docs/ .claude/`
