# 育儿知识库 · Claude Code + DeepSeek 实施指南

> 目标：把你已完成项目（掌柜智库 `shopkeeper_brain`）的工程经验，按截图里的 **spec coding** 流程，在 VS Code + Claude Code + DeepSeek 上完整复刻一遍新项目「育儿知识库」。
>
> 配套产物（本目录已生成，可直接拷进新项目）：
> - `CLAUDE.md` — Claude Code 项目记忆
> - `docs/01-概要设计总纲.md` — 阶段 1 初稿
> - `.claude/skills/dev-conventions/SKILL.md` — 开发规范 skill 初稿
> - `.claude/skills/spec-writer/SKILL.md` — SPEC 写作 skill 初稿

---

## 0. 全流程总览（对照截图）

| 阶段 | 流程图位置 | 你做什么 | AI 做什么 | 产出 | 出口条件（审核门） |
|---|---|---|---|---|---|
| S0 | PRD / 需求规格说明书 | 给需求 + 回答追问 | 读需求、读旧项目（只读）、反问澄清 | `docs/00-需求确认纪要.md` | 目标/范围/角色/场景无歧义 |
| S1 | 概要设计总纲 | 聊+学 → Plan → 逐条审 | 出 plan，批准后写总纲；提炼开发规范 skill | `docs/01-概要设计总纲.md`、`dev-conventions` skill | 技术选型/流程/目录/规范拍板 |
| S2 | 数据对象设计 | 审字段与枚举 | 设计实体、字段、枚举、Milvus/Mongo schema、接口 DTO | `docs/02-数据对象设计.md` | 字段与存储、SPEC 可对齐 |
| S3 | SPEC | 先审骨架再逐章审 | 写第一个模块 SPEC，验收后提炼 spec-writer skill | `docs/03-SPEC-M1-*.md`、`spec-writer` skill | 10 个固定章节齐全、用例可验 |
| S4 | 后端代码（SPEC→代码） | 批准 → 验收 | 按 SPEC 写代码、跑验证 | 代码 + 验收记录 + commit | 验收用例通过、自检清单过 |
| S5 | 代码（后续模块） | 重复审核/验收 | 用 spec-writer 写后续模块 SPEC → 实现 | M2/M3/M4 的 SPEC + 代码 | 每模块独立验收 |
| S6 | 前端代码 | 审页面、验收 | `chat.html` / `import.html` 改造 + 联调 | `page/*.html` | 页面可用、流式/来源正常 |
| S7 | 评估（可选） | 看指标/坏例 | Ragas 评估 + bad cases 分析调优 | `output/` 评估结果 | 指标有基线、坏例可归类 |

**贯穿始终的两条纪律**（截图绿色注释）：
1. **先聊 + 学，再 Plan；批准之前不写文件。** 一轮只问 2-3 个问题，逐字逐句审核。
2. **每个模块验收完就沉淀 skill。** 开发规范 skill 持续维护；SPEC 模板第一次沉淀后反复用。

---

## 1. 环境准备（Windows + VS Code）

### 1.1 前置条件
- Node.js 18+、Git for Windows、VS Code ≥ 1.98
- DeepSeek API Key（平台申请）

### 1.2 安装 Claude Code
```powershell
npm install -g @anthropic-ai/claude-code
```
VS Code 扩展：`Ctrl+Shift+X` 搜 **Claude Code**（Anthropic 官方），安装后重启窗口。

### 1.3 让 Claude Code 走 DeepSeek
**推荐**：写进 `C:\Users\<你>\.claude\settings.json`（扩展和 CLI 共用；已有文件就把 `env` 合并进去，别覆盖其他键）：

```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
    "ANTHROPIC_AUTH_TOKEN": "你的DeepSeek API Key",
    "ANTHROPIC_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-flash",
    "CLAUDE_CODE_SUBAGENT_MODEL": "deepseek-flash",
    "CLAUDE_CODE_EFFORT_LEVEL": "max",
    "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "786432"
  }
}
```

然后在 VS Code 设置里搜 **Claude Code: Disable Login Prompt** 勾上（第三方接口不需要登录 Anthropic 账号），重启 VS Code。
> 模型名/变量以 DeepSeek 官方文档当前值为准（`deepseek-flash`、`deepseek-flash[1m]`；`claude-opus*` 会自动映射到 `deepseek-v4-pro`）。

**备选**（临时 PowerShell 会话）：按 DeepSeek 文档设置同名 `$env:ANTHROPIC_*` 变量即可，但每次重开终端要重设，不推荐长期用。

### 1.4 在 VS Code 里怎么用
- **主力：集成终端跑 CLI**（`Ctrl+\`` → `claude`）。CLI 功能最全：skills、plugins、MCP、slash 命令。
- **辅助：扩展聊天面板**（`Ctrl+Shift+Esc` 新标签打开）。适合看 diff、点批准。
- **Plan 模式**：终端里 `Shift+Tab` 循环切换权限模式到 **plan**（只能读+出计划，不能改文件）；扩展面板在输入框下方点模式名切换。
- 常用命令：`/status`（看模型/环境）、`/model`、`/skills`、`/reload-skills`、`/plugin`、`/compact`。

### 1.5 安装 superpowers（推荐）
在 `claude` 会话里：
```text
/plugin marketplace add obra/superpowers-marketplace
/plugin install superpowers@superpowers-marketplace
```
（官方市场也可：`/plugin install superpowers@claude-plugins-official`）
它提供 brainstorm / write-plan / execute-plan / TDD 的强制纪律。截图里的 **grill-me / teach-me** 是社区「聊+学」技能，装得上最好，装不上也不影响——下面每阶段的提示词已内置等价动作。

---

## 2. 初始化新项目（5 分钟）

1. 建目录：`D:\Project\project_02\parenting_brain`（与 `project_01\shopkeeper_brain` 平级）
2. 把本目录（`parenting_brain_scaffold`）的 `CLAUDE.md`、`.claude\`、`docs\` 拷进去
3. 拷需求：`docs\requirements\需求说明.md`
4. 初始化仓库，`.gitignore` 至少含 `.env`、`.venv/`、`__pycache__/`、`output/`、`logs/`、`.idea/`
5. VS Code 打开项目文件夹 → 集成终端 `claude` → `/status` 确认模型是 DeepSeek
6. 发送第一条消息（见阶段 0 提示词）

> 我（本脚手架）已经按这套流程把 **S1 初稿**（`01-概要设计总纲.md` + `dev-conventions` skill）先写好了。你可以直接从「S1 的逐条审核」开始；若让 Claude Code 重新生成，把这份当对照稿即可。

---

## 3. 分阶段操作 + 可直接粘贴的提示词

### 阶段 0 — PRD 对齐（先聊清楚）

```text
请先读 docs/requirements/需求说明.md，以及只读参考 D:\Project\project_01\shopkeeper_brain 的目录结构与 README 级别信息（不要改它任何文件）。

现在不要写任何文件，也不要写代码。用"老师带我学"的方式：
1) 用 10 行以内复述你对需求的理解；
2) 列出 5 个我认为最重要的 MVP 能力块；
3) 列出你判断的 6-8 个"必须我拍板"的模糊点，每次只问 2-3 个，等我回答后再问下一批。
```

验收：能说清"做什么/不做什么/给谁用/核心数据从哪来"。

### 阶段 1 — 概要设计总纲

**S1.1 聊+学（先不开写）**
```text
基于刚才对齐的结论，用"聊+学"的方式给我讲概要设计要决定的 4 件事：
- 技术选型怎么定（语言/框架/中间件），每个给出 2 个候选 + 推荐 + 理由
- 核心流程（MVP）怎么画，先口头过一遍导入图和检索图
- 模块怎么切，哪些直接复用掌柜智库、哪些要改造/新增
- 开发规范里最容易踩的 5 条
讲完让我提问；不要写文件。
```

**S1.2 进入 Plan 模式**（`Shift+Tab` 切到 plan）
```text
切到 plan 模式。根据我们刚才聊的，输出写 docs/01-概要设计总纲.md 的执行计划：
- 章节清单（按我的结构：项目定位/范围、技术选型、核心流程、模块划分、目录结构、开发规范、架构图、待确认问题）
- 每章 1-2 句写什么
- 需要我先拍板的点（如集合名、是否保留联网搜索/图片摘要）
只给计划，不写文件，等我批准。
```

**S1.3 生成初稿**（批准后切回默认模式 / accept edits）
```text
按批准的计划写 docs/01-概要设计总纲.md 初稿。要求：
- 中文、表格优先；技术选型写理由，并标注"复用/改造/新增"
- 核心流程用编号步骤 + 节点名 + 写入 state 的字段
- 架构图用 mermaid
- 结尾列"待确认问题"清单
写文档即可，不要动代码文件。
```

**S1.4 逐条审核**（这是最关键的一步）
```text
我来逐条审核，只改我指出的点，改完给我 diff 摘要：
1) ...（例如：Q2 联网搜索默认关闭）
2) ...
```

**S1.5 提炼开发规范 skill**
```text
把 docs/01-概要设计总纲.md 的「开发规范」章节提炼成 .claude/skills/dev-conventions/SKILL.md：
- frontmatter 的 name: dev-conventions；description 里带上触发词（写代码、实现节点、新增接口、新增配置、评审代码）
- 正文覆盖：分层依赖、命名、节点 7 步模板、state、配置、提示词、日志异常、接口 SSE、存储命名、git、自检清单、维护规则
- 控制篇幅、表格优先；文件末尾加「变更记录」
写完后告诉我怎么验证它能被触发。
```

**S1.6 验证 skill**：新开会话发 `按开发规范给我讲一下节点应该怎么写`，能看到自动加载 `dev-conventions`；或直接 `/dev-conventions`。

### 阶段 2 — 数据对象设计

```text
进入阶段 2：数据对象设计。先聊+学（plan 模式），再写 docs/02-数据对象设计.md。
先给章节骨架计划，等我确认后写。必须覆盖：
1) 实体清单：Content（知识内容）、Chunk（切片）、ChatMessage（会话记录）、ImportTask（任务）、QueryFilters（检索条件）
2) 每个实体的字段表：字段名、类型、必填、枚举值、示例、来源（谁写入）
3) 枚举集中定义：内容类型 5 种、年龄段 4 种、问题类型（含"其他"）、任务状态
4) Milvus：parenting_chunks 与 parenting_docs 的字段、类型、向量维度、标量过滤字段、索引
5) MongoDB：parenting_kb.chat_history 文档结构（与旧项目对比改动）
6) 接口 DTO：/upload、/query、/history、/stream 的请求/响应字段
字段名必须和 docs/01-概要设计总纲.md 一致。
```

审核重点：字段是否覆盖需求"每条内容建议包含的 9 个字段"；枚举是否完整；过滤字段是否都可标量过滤。

### 阶段 3 — SPEC（先做 M1）

模块拆分建议（每个模块单独一份 SPEC，逐块验收）：

| 模块 | 内容 | 优先级 |
|---|---|---|
| M1 内容导入链路 | `/upload`、`/status`、Import Graph（entry → pdf_to_md → split → metadata_extract → bge_embedding → import_milvus） | 第一个 |
| M2 检索问答链路 | `/query`、`/stream`、Query Graph（query_confirm → 检索三路 → RRF → Rerank → answer_output） | 第二 |
| M3 会话历史 + 前端 | `/history`、`chat.html`、`import.html` | 第三 |
| M4 评估与调优 | `api/test.py` + 育儿问答测试集 + bad cases | 可选 |

**S3.1 写第一个模块 SPEC**
```text
进入阶段 3：为第一个模块「M1 内容导入链路」写 SPEC，输出 docs/03-SPEC-M1-内容导入链路.md。
先读 docs/02-数据对象设计.md 和 .claude/skills/dev-conventions/SKILL.md。
先给章节骨架计划（10 个固定章节），我批准后逐章写（每次 2-3 章，等我确认再继续）：
篇章：1 模块目标与边界 / 2 核心流程 / 3 核心处理逻辑 / 4 数据结构 / 5 接口设计 / 6 程序文件清单 / 7 函数说明 / 8 伪代码 / 9 验收用例 / 10 待确认问题
只写设计，不写可运行代码；伪代码足够。
```

**S3.2 审核 SPEC** → **S3.3 验收后提炼 spec-writer skill**（本脚手架已放初稿，M1 做完再按实际调整）：
```text
把 M1 SPEC 的固定结构和写作要求更新进 .claude/skills/spec-writer/SKILL.md（本脚手架已有 v0.1 初稿，按刚才实际经验修订）。
以后我说「/spec-writer M2 检索问答链路」就按这套直接产出 docs/03-SPEC-M2-*.md。
```

### 阶段 4 — 后端实现 M1 + 验收

**写代码前**：确认计划 → 切 accept edits 或手动批准。
```text
按 docs/03-SPEC-M1-内容导入链路.md 实现 M1。开始前先：
1) 复述文件清单与改动点，等我确认
2) 先读 .claude/skills/dev-conventions/SKILL.md 并逐条遵守
3) 可复用 D:\Project\project_01\shopkeeper_brain 的代码，但不要修改旧项目；新项目集合名/字段按新 SPEC
每完成一个文件就停下告诉我，不要一次全部写完。
```

**验收步骤（示例）**：
```bash
# 1) 语法/导入检查
uv run python -m py_compile api/file_import_service.py processor/import_processor/main_graph.py
# 2) 启动导入服务（8000）
uv run .venv/Scripts/python.exe api/file_import_service.py
# 3) 浏览器打开 http://127.0.0.1:8000/import 上传一份育儿资料
# 4) 轮询状态 http://127.0.0.1:8000/status/<task_id>
# 5) 查 Milvus 是否有数据 / 看 logs/ 是否有报错
```
验收通过 → 小步 commit：
```text
验收通过。按 dev-conventions 的 git 规范，给出本次 commit message 并拆成 1-3 个提交。
```

### 阶段 5 — 循环做 M2 / M3 / M4

每个模块固定三步：
1. `/spec-writer M2 检索问答链路` → 出 SPEC → 审核
2. 实现 → 验收（curl `/query` 非流式 / SSE `/stream` / 查 Mongo 历史）
3. 如有新约定 → 更新 `dev-conventions` skill；有新坑 → 记入 SPEC 或 CLAUDE.md

### 阶段 6 — 前端页面

```text
按 M3 SPEC 改造 page/import.html 与 page/chat.html：
- chat.html：问题输入、年龄段/问题类型筛选 chips、流式渲染（监听 delta/final）、来源卡片（文章标题/内容类型/年龄段/问题类型/场景）、历史记录、清空
- import.html：上传、任务状态轮询、元数据展示
先给改动计划，再逐文件改；每改完一个文件停下让我看效果。
```
验收：浏览器打开 `http://127.0.0.1:8001/chat.html`（注意根路径 `/` 默认 404，直接访问 `/chat.html`），提问看流式 + 来源。

### 阶段 7 — 评估与调优（可选）

```text
基于 api/test.py（Ragas）和育儿问答测试集做评估：
- 先生成 30-50 条育儿问答测试集 CSV（问题/标准答案/分类/来源）
- 跑 4 指标：faithfulness / answer_relevancy / context_precision / context_recall
- 导出结果与 bad cases，按"检索没召回 / 召回错 / 生成跑偏 / 过滤条件错"归类，给出调优建议
```

---

## 4. 审核清单（每个审核门看什么）

**概要设计总纲**：① MVP 边界清晰 ② 技术选型有理由 ③ 两条核心流程可闭环 ④ 模块划分与旧项目映射明确 ⑤ 目录结构无歧义 ⑥ 规范可执行 ⑦ 架构图与流程一致 ⑧ 待确认问题都有默认建议

**数据对象设计**：① 需求里 9 个内容字段齐全 ② 枚举完整（含兜底值） ③ Milvus 字段类型/维度/索引正确 ④ 过滤字段可标量过滤 ⑤ Mongo 文档与旧项目兼容 ⑥ 接口 DTO 与前端字段对齐 ⑦ 命名与总纲一致

**SPEC**：① 10 个章节齐全 ② 流程每步能落到文件/节点 ③ 核心处理逻辑有异常分支 ④ state 字段表标注读写方 ⑤ 接口有错误场景 ⑥ 文件清单无遗漏 ⑦ 函数入参/出参/异常清楚 ⑧ 验收用例可执行、含异常用例

**代码验收**：① `py_compile` 通过 ② 能启动服务 ③ 正常用例通过 ④ 异常用例有兜底不崩 ⑤ 日志可定位 ⑥ 无硬编码、配置三处同步

---

## 5. Skill 沉淀与维护

| skill | 何时建/改 | 怎么改 |
|---|---|---|
| `dev-conventions` | 阶段 1 建初稿；每模块验收后如出现新约定就追加 | 让 Claude Code：「把这条新约定追加到 dev-conventions skill 并记变更记录」 |
| `spec-writer` | 第一个模块 SPEC 验收后建；之后每遇到模板不足就补 | 同上，并让它保留固定 10 章节 |

判断标准：同一段提示词/检查清单你复制粘贴 ≥ 2 次，就该沉淀成 skill。
Skill 位置：项目级 `.claude/skills/<name>/SKILL.md`（提交 git，跟着仓库走）；个人级放 `~/.claude/skills/`。
改完 skill 若没生效，`/reload-skills` 或新开会话。

---

## 6. 常见坑（提前避）

1. **扩展走不了 DeepSeek**：没设 `disableLoginPrompt` 会卡在登录；`~/.claude/settings.json` 的 `env` 要写全（尤其 `ANTHROPIC_BASE_URL` 与 `ANTHROPIC_AUTH_TOKEN`）。
2. **模型名写错**：以 DeepSeek 官方文档为准；不要写 `claude-*` 以外的未知名字（会 400）。
3. **一上来就让它写全项目**：一定按"聊+学 → plan → SPEC → 一模块 → 验收 → 沉淀"走；每步批准再写。
4. **上下文太长跑偏**：长会话 `/compact`，或新开会话让它先读 `CLAUDE.md` + 相关 `docs/`。
5. **它擅自改已审核文档**：在 `CLAUDE.md` 里已写死规则；每次方案变更前让它先说理由。
6. **旧项目参考别改坏**：只读 `D:\Project\project_01\shopkeeper_brain`，不要在新项目里改旧项目。
7. **Windows 编码**：CSV 用 `utf-8-sig`（Excel 直接开不乱码）；路径用 `pathlib` / raw string，别拼反斜杠字符串。
8. **端口/地址**：导入服务 8000、检索服务 8001；根路径 `/` 无路由会 404，直接访问 `/chat.html`、`/import`；中间件地址在 `.env`（192.168.74.129），先确认 MongoDB/Milvus/MinIO 已启动。
