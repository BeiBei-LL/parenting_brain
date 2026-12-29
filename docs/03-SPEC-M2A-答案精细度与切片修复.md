# SPEC - M2A 答案精细度与切片修复（v1.0 已审核冻结）

| 项 | 内容 |
|---|---|
| 模块编号 | M2A（M2 检索问答链路的增量优化，附带 M1 切片预处理修复与一次重导） |
| 模块名称 | 答案精细度优化（`answer_out.prompt`）+ 切片标题归一化与章标题残片清理（`node_document_split`）+ 重导与评估对比 |
| 文档版本 | v1.0（已审核冻结，2026-12-29） |
| 日期 | 2026-12-29 |
| 状态 | **已实现、部分通过验收**（2026-12-29，D25）：12 条用例 11 通过、用例 3 失败；剩余问题由 M2B 承接 |
| 依赖 | M1 / M1A / M2 / M3 已实现；`eval/eval.py`、`eval/qa.csv`、现有 `eval/qa_result.csv` 基线；Milvus / MinIO / MinerU 可用；`doc/儿童性格心理学.pdf`（300 页，整本重导） |
| 参考 | Ragas 0.4.4 `ragas/metrics/_context_precision.py`（判定口径）；2026-12-29 的 Q1/Q6 诊断结果（见 §0） |
| 下一步 | 已登记 D25（部分通过）；后续见 `docs/03-SPEC-M2B-过滤降级与答案裁剪.md`（方向① content_type 约束 + 0 命中降级重查 + 列举型 prompt v1.2）；Q6“奖罚分明”未进 RRF 前 10 属召回/排序问题，另批调参 |

> 范围一句话：**A（答案精细度）= 改 `answer_out.prompt`**，让答案先直接回答问题、按题型裁剪板块、只依据参考内容不扩写；**C（切片修复）= 在 `node_document_split` 里加两个纯本地步骤**（标题层级归一化 + 章标题残片过滤），再**重导《儿童性格心理学》**让修复落进 Milvus。两件事一起做、一起用同一套 10 题重跑评估对比。

---

## 0. 背景与诊断依据（为什么做 A 和 C）

Ragas `context_precision` 只用「问题 + 标准答案 GT + 每条上下文」让 LLM 判 0/1 后按名次算 Average Precision，**不看答案**；“答案长、GT 短”影响的是 `answer_correctness` / `answer_relevancy`。2026-12-29 对 Q1、Q6 的实测（`query_app.invoke` + Ragas 判定 prompt 复算）：

| 题 | 现象（实测） | 数值 |
|---|---|---|
| Q1 四种类型与颜色 | 重排保留 8–9 条（10 候选只剪掉尾部）：混入 2 条小测试题、别章案例、分数阐释；能独立支撑“四类+四色”的只有 `目录_1(#0002，0.7621，排第 4)` 与 `序言_1(#0007，0.7406，排第 6)` | context_precision 0.3833（复算 0.5333，判定有波动）；answer_correctness 0.3927；答案 799 字，GT 69 字 |
| Q6 表现型教养建议 | 重排保留 8–9 条：亲切型 4 条 + 指导型 1 条 + 目录残片 1 条（`#0235`，67 字，rerank 0.9596 排第 2）；正文建议块（奖罚分明等）**没进 RRF 前 10**；只有 `目录_1`（排第 1）与 `奖罚分明`（排第 7）被判 1 | context_precision 0.6429（复算一致）；context_recall 0.8333；answer_correctness 0.2955；答案 799 字，GT 93 字 |

根因（对应本 SPEC 的两项修复）：

1. **答案侧（A）**：`answer_out.prompt` 强制五段式且没有“先答后展 / 按题型裁剪 / 不许扩写”的约束，事实型问题也硬写【方法建议】【沟通话术】【注意事项】，答案 799 字里大量 GT 没有的扩写 → `answer_correctness` 0.39 / 0.30。
2. **切片标题层级（C-1）**：合并后 Markdown 中 `## 面对表现型孩子，聪明父母教养有妙招`（第 826 行）与 `## 面对思考型孩子，聪明父母教养有妙招`（第 1290 行）是二级标题，与子小节同级 → 标题栈被覆盖，表现型/思考型教养建议块的标题变成 `# 表现型孩子的性格心理ABC_## 奖罚分明，让孩子明白对错_1`，丢失“面对…教养有妙招”父标题；而指导型（第 1732 行）、亲切型（第 2206 行）的同名标题是 `#` 一级标题，所以库内 title 含“面对亲切型孩子”70+ 条、“面对指导型孩子”16 条，“面对表现型孩子 / 面对思考型孩子”为 0 条 → 问“教养建议”时检索偏向亲切型。涉及 28 个切片（`#0059–#0108`）。
3. **章标题残片（C-2）**：MinerU 把“第十章 正确识别孩子的逆反心理，安抚孩子的反常情绪”一行排在第九章末尾（第 3112 行，非标题）→ 切片 `#0235` 正文只有这一行（25 字），被 rerank 打 0.9596 高分。

---

## 1. 模块目标与边界

### 1.1 做什么（MVP 必须）

| # | 目标 | 验收口径（见 §9） |
|---|---|---|
| G1 | 重写 `common/prompt/answer_out.prompt`：先答后展、按题型裁剪板块（事实/列举型只写【详细解释】+【参考来源】，其余写“暂无”；咨询型保留完整五段）、参考内容是目录/标题时只照列标题不扩写、全文 ≤ 500 字、来源 ≤ 3 条 | §3.1；用例 1、2、3、4 |
| G2 | `node_document_split` 切片前新增**标题层级归一化**：把 `#{2,6}` 级、文本匹配“面对…孩子，…妙招”的标题提升为 `#` 一级，使其成为后续小节的父标题（指导型/亲切型已是 `#`，不受影响） | §3.2；用例 5、6 |
| G3 | `node_document_split` 切片后新增**章标题残片过滤**：去掉首行标题后正文仅 1 行非空、匹配 `^第X章`、< 50 字、不含图片的切片丢弃（当前只命中 `#0235`） | §3.3；用例 7 |
| G4 | 用现有导入接口重导 `doc/儿童性格心理学.pdf`：修复后的 title 落库，`儿童性格心理学` 变为 288 条连续 `#0000–#0287`，其他 2 篇文档/chunks 与 doc 元数据不变 | §3.5；用例 8、9 |
| G5 | 备份旧评估结果后重跑 `eval/eval.py`（10 题），产出前后对比表 | §3.6；用例 10 |

### 1.2 不做什么（划清边界）

- **不改 `query_confirm.prompt` / `filters` / `content_type`**（低分方向① 是另一批改动，不在本 SPEC）。
- **不改重排与召回参数**：`node_rerank.py`、`node_rrf.py`、`node_search_embedding*.py`、`common/constants/query_constants.py` 均不改（断崖阈值/MAX_TOPK 调参另议）。
- **不新增“总览 chunk”**、不改切片算法本体（标题栈、`CHUNK_SIZE/CHUNK_MIN`、细切、合并逻辑均不动）。
- **不改接口与页面**：`api/`、`page/`、`state.py`、`main_graph.py` 不改；不改集合 schema、不改字段。
- **不改 `eval/eval.py`、`eval/qa.csv`**（只重跑、只备份旧结果）。
- **不清理 MinIO 旧对象**（重导会产生新的 `raw/{task_id}/…`，旧对象保留）。
- **不改 M1 / M1A / M2 / M3 已冻结 SPEC 正文**；本 SPEC 是增量依据，验收记录回填在本 SPEC。
- **不新增依赖、不新增环境变量、不改 `.env`**。

### 1.3 改动点图

```text
【A. 答案精细度】
common/prompt/answer_out.prompt（重写）
   └─ node_answer_output（不改，按原 3 个变量渲染）
        context / history / question 变量名不变

【C. 切片修复（node_document_split）】
step_1_validate_and_get_data（不变）
   └─ step_1b_normalize_chapter_headings（新增，纯字符串）
        └─ step_2_split_document_by_title（不变）
             └─ step_3_refine_split_and_merge_chunks（不变）
                  └─ step_3b_drop_chapter_title_residue（新增，纯列表）
                       └─ step_4_padding_chunks_metadata（不变）
                            └─ step_5_assign_chunk_ids_and_backup（不变，chunk_id 重排）

【重导（运行步骤）】
POST /upload doc/儿童性格心理学.pdf（8000，现有接口）
   → node_pdf_to_md（M1A 切 2 片不变）→ node_md_img → node_document_split（含 C1/C2）
   → node_metadata_extract → node_bge_embedding → node_import_milvus（同 file_title 先删后插）

【评估（运行步骤）】
eval/qa_result.csv → 备份为 eval/qa_result_before_ac.csv → 重跑 eval/eval.py → 新 qa_result.csv → 对比表
```

---

## 2. 核心流程

### 2.1 答案生成（A，`node_answer_output` 不变）

| 步 | 动作 |
|---|---|
| 1 | `load_prompt("answer_out", context=..., history=..., question=...)` 渲染新 prompt（变量名、变量个数不变） |
| 2 | LLM 按新规则生成：先 1–3 句给结论；事实/列举型在【详细解释】逐条列要点、其余三块写“暂无”；咨询型保持五段完整 |
| 3 | 其余（流式/非流式、`sources`、`image_urls`、`prompt`、历史写入、SSE）全部不变 |

### 2.2 切片前标题归一化（C-1，新增子步骤）

| 步 | 动作 | 写入 |
|---|---|---|
| 1 | `step_1_validate_and_get_data(state)`（不变） | `md_content`、`file_title`、`md_path` |
| 2 | `step_1b_normalize_chapter_headings(md_content)`：逐行扫描，跳过 ```/~~~ 围栏代码块；对 `^#{2,6}\s+(面对.+?孩子[，,].*?妙招)\s*$` 的行改写为 `# {标题}`（去掉原 `#` 前缀） | 返回归一化后的 `md_content`（不回写 md 文件） |
| 3 | 用归一化后的 `md_content` 走原 `step_2` → `step_5` | `chunks`（含修复后的 title/content） |

### 2.3 切片后残片过滤（C-2，新增子步骤）

| 步 | 动作 |
|---|---|
| 1 | 对 `step_3` 输出的每个 chunk 取正文 `body`：`content` 按行拆分，若首行 `strip()` 以 `#` 开头则去掉首行，其余为 `body`（注意：细切块的 `title` 带 `_1` 后缀而首行是父标题，**不能**用 `title + "\n"` 去切） |
| 2 | `body` 的非空行仅 1 行，且该行长度 < 50，且匹配 `^第[一二三四五六七八九十百零〇两0-9]+章`（行首、后可空白或结束），且不含 `![` → 丢弃该 chunk |
| 3 | 记录 `logger.info`：丢弃数量 + 被丢弃的 title 列表（最多前 5 条）；若过滤后为空 → `raise ValueError("切片过滤后为空")` |

### 2.4 重导与评估（运行步骤，不改代码）

见 §3.5、§3.6。

---

## 3. 核心处理逻辑

### 3.1 A：`common/prompt/answer_out.prompt` 新全文（v1.1）

```text
你是育儿知识库的育儿助手。请严格依据【参考内容】回答【用户问题】，可结合【历史对话】理解上下文。
要求：
1. 只使用【参考内容】中的事实、方法与条目，不得编造，也不要补充常识性扩展；参考内容不足以回答时，明确说明"知识库中暂未找到……"，并给出通用且安全的育儿提示。
2. 先回答再展开：【详细解释】开头先用 1～3 句话直接给出结论，再补充原因或判断。
3. 按问题类型裁剪内容：
   - 事实型/列举型问题（是什么、哪几种、有哪些、有什么区别等）：在【详细解释】中按参考内容逐条列全要点（分类、颜色、条目清单等）；参考内容若只是目录或标题列表，就照标题逐条列出，不得替每条补写正文；【方法建议】【沟通话术】【注意事项】写"暂无"。
   - 咨询型问题（怎么办、如何引导、怎么沟通等）：在【详细解释】后，严格按参考内容给出【方法建议】（分点、可操作）、【沟通话术】（可直接对孩子说的话，用引号标出）、【注意事项】（避免的做法、何时寻求专业帮助）；参考内容没有的写"暂无"。
4. 回答使用简体中文，温和、共情、不评判家长；结构固定为以下五个部分，没有内容的写"暂无"：
   【详细解释】说明原因与判断
   【方法建议】分点列出可操作的步骤
   【沟通话术】给家长可以直接对孩子说的话，用引号标出
   【注意事项】需要避免的做法、何时寻求专业帮助
   【参考来源】只列实际用到的资料标题，最多 3 条
5. 全文简洁，一般不超过 500 字；不重复问题表述、不整段照抄参考内容、不输出与问题无关的寒暄。
6. 如果【参考内容】包含 Markdown 图片（![...](...)），请在相关位置保留该图片语法，不要修改 URL。
7. 涉及疾病、用药、心理诊断等问题时，只做科普性说明，提醒家长咨询医生或专业人士，不做诊断。

【参考内容】
{context}

【历史对话】
{history}

【用户问题】
{question}
```

要点：
- 只保留 `{context}`、`{history}`、`{question}` 三个占位符，不得出现其他 `{` `}`（`load_prompt` 用 `str.format`）。
- 五段标题全部保留（没内容的写“暂无”）→ M2 用例 1 “答案含五个小标题”仍成立。
- “照标题逐条列出、不得替每条补写正文”专门修 Q6（参考内容只有目录/标题时答案硬编）。

### 3.2 C-1：`step_1b_normalize_chapter_headings(md_content)`

**常量**（`node_document_split.py` 顶部）：

```python
MAJOR_SECTION_HEADING_PATTERN = re.compile(
    r"^(#{2,6})\s+(面对.+?孩子[，,].*?妙招)\s*$"
)
```

**规则**：
1. 逐行处理；维护围栏状态 `is_code`（行 `strip()` 以 ``` 或 ~~~ 开头时翻转；围栏内原样输出、不匹配）。
2. 行 `strip()` 匹配 `MAJOR_SECTION_HEADING_PATTERN` → 输出 `"# " + 第 2 捕获组.strip()`，计数 `promoted += 1`；否则原样输出。
3. `promoted > 0` 时 `logger.info(f"标题层级归一化：提升 {promoted} 个章节标题为一级标题")`。
4. 返回 `"\n".join(lines)`；不动 `state["md_path"]` 指向的 md 文件，也不改 `state["md_content"]` 以外的字段（节点内把它作为局部变量传给 `step_2`）。

**匹配/不匹配示例**：

| 输入行 | 输出 | 说明 |
|---|---|---|
| `## 面对表现型孩子，聪明父母教养有妙招` | `# 面对表现型孩子，聪明父母教养有妙招` | 第 826 行，本次要修 |
| `## 面对思考型孩子，聪明父母教养有妙招` | `# 面对思考型孩子，聪明父母教养有妙招` | 第 1290 行，本次要修 |
| `# 面对指导型孩子，聪明父母教养有妙招` | 不变 | 已是一级 |
| `# 面对亲切型孩子，聪明父母教养有妙招` | 不变 | 已是一级 |
| `### 面对敏感型孩子，聪明父母的沟通妙招` | `# 面对敏感型孩子，聪明父母的沟通妙招` | 2–6 级统一提升 |
| `## 奖罚分明，让孩子明白对错` | 不变 | 不含“面对…孩子…妙招” |
| `## 面对孩子，这些建议更重要` | 不变 | 无“孩子[，,]…妙招” | 
| 代码块里的 `## 面对…孩子…妙招` | 不变 | 围栏内跳过 |

**对标题栈的预期效果**（`step_2` 逻辑不变）：
`# 面对表现型孩子，聪明父母教养有妙招`（h1）替换 `# 表现型孩子的性格心理ABC`，其后的 `## 若是性格优势就给予鼓励` 等子小节标题变为
`# 面对表现型孩子，聪明父母教养有妙招_## 若是性格优势就给予鼓励_1`（与指导型现有格式一致）；第 1038 行 `## 第三章…` 无正文不产生 chunk，紧接着第 1040 行 `# 思考型孩子的性格心理ABC` 重置栈；思考型同理。

### 3.3 C-2：`step_3b_drop_chapter_title_residue(chunks)`

**常量**：

```python
CHAPTER_TITLE_LINE_PATTERN = re.compile(r"^第[一二三四五六七八九十百零〇两0-9]+章(\s|$)")
RESIDUE_MAX_BODY_CHARS = 50
```

**判定**（对每个 chunk）：
1. 取 `body`：`content.splitlines()`；若首行 `strip().startswith("#")` 则 `body = "\n".join(lines[1:])`，否则 `body = content`。
2. `body_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]`。
3. 满足 `len(body_lines) == 1` 且 `len(body_lines[0]) < RESIDUE_MAX_BODY_CHARS` 且 `CHAPTER_TITLE_LINE_PATTERN.match(body_lines[0])` 且 `"![" not in body_lines[0]` → 丢弃，收集到 `dropped`；否则保留。
4. 若 `dropped` 非空：`logger.info(f"残片过滤：丢弃 {len(dropped)} 个章标题残片切片：{titles}")`（`titles` 最多列前 5 个 `chunk.get("title")`，用“；”连接）。
5. 若 `kept` 为空 → `raise ValueError("切片过滤后为空")`；返回 `kept`。

**对现有数据的命中**：仅 `#0235`（body = `第十章 正确识别孩子的逆反心理，安抚孩子的反常情绪`，25 字）；`#0254`（23 字，句号结尾）与 `#0282`（26 字，句号结尾）不匹配章标题正则，**保留**。

### 3.4 `node_document_split` 节点编排（保留 `@node_log` + 7 步 TODO 风格）

```python
@node_log("node_document_split")
def node_document_split(state):
    # TODO 1. 登记运行中任务（不变）
    # TODO 2. 校验并获取 Markdown 内容（step_1，不变）
    # TODO 3. 标题层级归一化（新增）：md_content = step_1b_normalize_chapter_headings(md_content)
    # TODO 4. 按标题栈语义切分（step_2，不变）
    # TODO 5. 超长细切与短块合并（step_3，不变）→ 章标题残片过滤（新增）：chunks = step_3b_drop_chapter_title_residue(chunks)
    # TODO 6. 补齐元数据（step_4，不变）→ 分配 chunk_id 并备份 JSON（step_5，不变）
    # TODO 7. 写回 state / 登记完成 / 返回（不变）
```

- 两个新函数都用 `@step_log("document_split.step_1b_normalize_chapter_headings")` / `@step_log("document_split.step_3b_drop_chapter_title_residue")`（与现有 `step_log` 命名一致；括号内层名以 SKILL 规范为准，前缀保持 `document_split.`）。
- `step_5` 仍在过滤之后执行 → `chunk_id` 由 0 连续重排、备份 JSON 与入库一致。
- 不新增图节点、不改 `state.py` / `main_graph.py`。

### 3.5 重导运行步骤（不是代码改动，写进实施指令与验收）

1. 确认虚拟机已开机、Milvus 9091 `/healthz` 为 OK；清代理或设置 `NO_PROXY=192.168.74.129,localhost,127.0.0.1`（否则连不上 Milvus）。
2. 启动 8000：`uv run .venv/Scripts/python.exe -m api.file_import_service`（或现有启动方式，按 dev-conventions §15）。
3. `POST http://127.0.0.1:8000/upload`，form-data `file=@doc/儿童性格心理学.pdf`，拿 `task_id`；轮询 `GET /status/{task_id}` 直到 `completed`（M1A 切 2 片约 10–15 分钟，可按 M1A 用例 6 的 610s 预估）。
4. 重导后核对（写进验收记录）：chunks 288 条连续、title 修复、残片消失、`docs.chunk_count=288`、其他 2 篇不变、MinIO 20 图 + raw 存在、`/contents/儿童性格心理学` 正常。
5. 重导前先备份 `eval/qa_result.csv` → `eval/qa_result_before_ac.csv`（旧基线留痕）。

### 3.6 评估重跑（不改 `eval/eval.py`）

- 命令：`uv run python eval/eval.py`（输出覆盖 `eval/qa_result.csv`；逐题写行，约 6–8 分钟）。
- 记录 10 题 5 项指标前后对比（旧：`qa_result_before_ac.csv`；新：`qa_result.csv`），在验收记录里给一张对比表（含每题 5 指标 + 均值；空值题如实标出）。
- 关注：Q1/Q6 的 context_precision、context_recall（C 的效果）；Q1/Q6 的 answer_correctness、answer_relevancy 与答案字数（A 的效果）；其它题是否退化。

---

## 4. 数据结构

### 4.1 切片字段（不变）

`chunk_id / file_title / title / parent_title / part / content` 字段名与含义不变；`title`、`parent_title`、`content` 首行的**值**因归一化变化（例：`# 表现型孩子的性格心理ABC_## 奖罚分明，让孩子明白对错_1` → `# 面对表现型孩子，聪明父母教养有妙招_## 奖罚分明，让孩子明白对错_1`）。

### 4.2 《儿童性格心理学》重导前后基线

| 项 | 重导前（当前库） | 重导后（预期） |
|---|---|---|
| chunks（`file_title=儿童性格心理学`） | 289（`#0000–#0288`） | 288（`#0000–#0287`，过滤 1 条残片后重排） |
| title 含“面对表现型孩子” | 0 | 13（6 个小节，`_1`/`_2`/`_3` 分片） |
| title 含“面对思考型孩子” | 0 | 15（7 个小节，分片） |
| title 含“表现型孩子的性格心理ABC_## 奖罚分明”等 28 条旧标题 | 28 | 0（全部变为“面对…教养有妙招_## …”） |
| 章标题残片（正文单行 `第X章`） | 1（`#0235`） | 0 |
| docs 行 | `doc_id=儿童性格心理学, article_title=儿童性格心理学, author=李群锋, content_type=知识科普, age_group=通用, problem_type=通用, scenario="", chunk_count=289` | 元数据字段同上，`chunk_count=288`（若 metadata_extract 重新生成的值与基线有差，记录差异，不判失败） |
| 其他 doc | `儿童性格心理学_节选` 6、`孩子发脾气时的家庭应对方法` 9 | 不变（6 / 9） |

### 4.3 Prompt 变量（不变）

`answer_out.prompt` 仅 `{context}`、`{history}`、`{question}`；`prompt` state 字段仍保存渲染后的全文。

---

## 5. 接口与函数设计

### 5.1 `processor/import_processor/nodes/node_document_split.py`（修改）

| 名称 | 类型 | 签名 / 值 | 说明 |
|---|---|---|---|
| `MAJOR_SECTION_HEADING_PATTERN` | 常量 | `re.compile(r"^(#{2,6})\s+(面对.+?孩子[，,].*?妙招)\s*$")` | 3.2 |
| `CHAPTER_TITLE_LINE_PATTERN` | 常量 | `re.compile(r"^第[一二三四五六七八九十百零〇两0-9]+章(\s|$)")` | 3.3 |
| `RESIDUE_MAX_BODY_CHARS` | 常量 | `50` | 3.3 |
| `step_1b_normalize_chapter_headings` | 函数 | `(md_content: str) -> str` | 纯函数；跳过围栏代码块；日志 1 条 |
| `step_3b_drop_chapter_title_residue` | 函数 | `(chunks: list[dict]) -> list[dict]` | 纯列表过滤；日志 1 条；空结果抛 `ValueError("切片过滤后为空")` |

不改 `step_1` / `step_2` / `step_3` / `step_4` / `step_5` 的既有行为与签名；`node_document_split` 内仅插入两处调用（§3.4）。

### 5.2 `common/prompt/answer_out.prompt`（修改）

按 §3.1 全文替换（UTF-8，保持 `.prompt` 后缀、无 BOM）。

### 5.3 接口、配置（不改）

HTTP 接口、SSE、Mongo 集合、Milvus schema、MinIO 键规则、环境变量、依赖均不改。

---

## 6. 程序文件清单

### 6.1 新增

| 文件 | 说明 |
|---|---|
| `docs/03-SPEC-M2A-答案精细度与切片修复.md` | 本 SPEC |
| `eval/qa_result_before_ac.csv` | 重跑前备份的评估基线（运行产物，不强制提交） |

### 6.2 修改

| 文件 | 改动 |
|---|---|
| `common/prompt/answer_out.prompt` | 按 §3.1 全文替换为 v1.1 |
| `processor/import_processor/nodes/node_document_split.py` | 新增 3 个常量 + 2 个 `@step_log` 函数；节点内插入 2 处调用（§3.4）；保留 `@node_log` 与 7 步 TODO 注释风格 |

### 6.3 明确不改

`processor/query_processor/**`（全部）、`api/**`、`page/**`、`processor/import_processor/{main_graph.py,state.py}`、其他导入节点、`utils/**`、`common/config/**`、`common/constants/**`、`common/prompt/` 里除 `answer_out.prompt` 以外的文件、`eval/eval.py`、`eval/qa.csv`、M1/M1A/M2/M3 已冻结 SPEC、`.claude/skills/**`。

### 6.4 依赖

无新增依赖；`uv.lock` 不动。

---

## 7. 函数说明（速查）

| 函数 | 输入 | 输出 | 要点 |
|---|---|---|---|
| `step_1b_normalize_chapter_headings(md_content)` | `str` | `str` | 逐行；围栏代码块跳过；匹配 → `# {标题}`；`promoted` 计数日志；幂等（已是 `#` 的行不再匹配） |
| `step_3b_drop_chapter_title_residue(chunks)` | `list[dict]` | `list[dict]` | 首行 `#` 开头则剥掉首行取 body；单行 + `^第X章` + <50 字 + 无 `![` → 丢弃；日志列 title；防全丢（`ValueError`） |
| `load_prompt("answer_out", ...)` | 3 个 kwarg | `str` | 不变；渲染失败即 `.format` 异常（占位符错会在用例 1 暴露） |

---

## 8. 伪代码

### 8.1 `step_1b_normalize_chapter_headings`

```python
@step_log("document_split.step_1b_normalize_chapter_headings")
def step_1b_normalize_chapter_headings(md_content: str) -> str:
    lines = md_content.split("\n")
    out_lines = []
    promoted = 0
    is_code = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            is_code = not is_code
            out_lines.append(line)
            continue
        if is_code:
            out_lines.append(line)
            continue
        match = MAJOR_SECTION_HEADING_PATTERN.match(stripped)
        if match:
            out_lines.append(f"# {match.group(2).strip()}")
            promoted += 1
            continue
        out_lines.append(line)
    if promoted:
        logger.info(f"标题层级归一化：提升 {promoted} 个章节标题为一级标题")
    return "\n".join(out_lines)
```

### 8.2 `step_3b_drop_chapter_title_residue`

```python
@step_log("document_split.step_3b_drop_chapter_title_residue")
def step_3b_drop_chapter_title_residue(chunks: list[dict]) -> list[dict]:
    kept, dropped = [], []
    for chunk in chunks:
        content = chunk.get("content") or ""
        lines = content.splitlines()
        body_lines_src = lines[1:] if (lines and lines[0].strip().startswith("#")) else lines
        body_lines = [ln.strip() for ln in body_lines_src if ln.strip()]
        is_residue = (
            len(body_lines) == 1
            and len(body_lines[0]) < RESIDUE_MAX_BODY_CHARS
            and CHAPTER_TITLE_LINE_PATTERN.match(body_lines[0]) is not None
            and "![" not in body_lines[0]
        )
        if is_residue:
            dropped.append(chunk)
            continue
        kept.append(chunk)
    if dropped:
        titles = "；".join(str(c.get("title") or "") for c in dropped[:5])
        logger.info(f"残片过滤：丢弃 {len(dropped)} 个章标题残片切片：{titles}")
    if not kept:
        raise ValueError("切片过滤后为空")
    return kept
```

### 8.3 `node_document_split` 主干（改造后）

```python
@node_log("node_document_split")
def node_document_split(state):
    task_id = state.get("task_id", "")
    add_running_task(task_id, "node_document_split")

    md_content, file_title, md_path = step_1_validate_and_get_data(state)

    md_content = step_1b_normalize_chapter_headings(md_content)
    chunks = step_2_split_document_by_title(md_content, file_title)

    chunks = step_3_refine_split_and_merge_chunks(chunks)
    chunks = step_3b_drop_chapter_title_residue(chunks)
    step_4_padding_chunks_metadata(chunks)
    step_5_assign_chunk_ids_and_backup(chunks, md_path, file_title)

    state["chunks"] = chunks
    add_done_task(task_id, "node_document_split")
    logger.info(f"[{task_id}] 文档切分完成，共 {len(chunks)} 个切片")
    return state
```

> TODO 编号按原 7 步结构顺延写成 7 步（见 §3.4 注释）；不强求代码逐行与上例相同，行为一致即可。

---

## 9. 验收用例

### 9.0 前置

- 虚拟机开机、Milvus 9091 `/healthz` OK；`NO_PROXY` 含 `192.168.74.129,localhost,127.0.0.1`；MinerU / VLM / 百炼配置可用（重导与评估需要）。
- 任何 mock 用例写「部分验证（mock）」；未真实执行的写「待执行（未验证）」并说明原因；不得虚报。

### 用例 1（静态/渲染）：`answer_out.prompt` v1.1 可渲染、变量不变

- `uv run python -c` 调 `load_prompt("answer_out", context="C", history="H", question="Q")` → 成功、无残留 `{}`、含五段标题与“暂无”字样；`grep` 确认只出现 `{context}` `{history}` `{question}`。
- 预期：通过。

### 用例 2（真实 LLM）：事实型 Q1 答案精细化

- `query_app.invoke(create_query_default_state(session_id="m2a_q1", is_stream=False, original_query="书中把孩子的性格分为哪四种类型？分别用什么颜色表示？"))`
- 检查：五段标题齐全；【详细解释】开头 1–3 句给出“表现型（红）/思考型（蓝）/指导型（黄）/亲切型（绿）”；【方法建议】【沟通话术】【注意事项】为“暂无”；全文 ≤ 600 字；【参考来源】≤ 3 条。
- 记录答案全文摘要与 `len(answer)`。

### 用例 3（真实 LLM）：列举型 Q6 答案精细化

- 同上，问题 `"面对表现型孩子，书中提出了哪些教养建议？"`。
- 检查：五段齐全；【详细解释】列出 6 条建议（若是性格优势就给予鼓励 / 循序渐进 / 肯定孩子 / 奖罚分明 / 别总当“消防员” / 和谁做朋友让孩子自己决定），不编造；其余三块“暂无”；≤ 600 字。

### 用例 4（真实 LLM，回归）：咨询型问题不退化

- 问题 `"3-6岁孩子发脾气怎么办？"`：五段齐全；【方法建议】分点非空、【沟通话术】含引号话术、【注意事项】非空；答案来自参考内容。
- 记录 `len(answer)` 与各段非空判断。

### 用例 5（纯函数）：`step_1b_normalize_chapter_headings`

- 合成 md 覆盖 §3.2 表 8 行情形（含 ``` 代码块内干扰行）；断言输出逐行等于期望、`promoted` 计数正确（日志）、二次调用结果不变（幂等）。

### 用例 6（本地真实数据，不调 MinerU/Embedding）：用现有 `_new.md` 切片

- 读 `output/20261229/48c2d74f560b4757/儿童性格心理学/儿童性格心理学_new.md`，依次调用 `step_1b` → `step_2` → `step_3` → `step_3b` → `step_4`（`step_5` 可写到临时路径验证，不改原目录/原 json）。
- 断言：共 288 chunks；title 含 `# 面对表现型孩子，聪明父母教养有妙招_##` 的切片 13 条（6 个小节：若是性格优势/循序渐进/肯定孩子/奖罚分明/消防员/和谁做朋友），含 `# 面对思考型孩子，聪明父母教养有妙招_##` 15 条（7 个小节：不吓唬/肯定孩子的进步/发掘孩子的闪光点/人前不教子/引导孩子把想法/乖巧不等于忍让/孩子不善表达）；不存在 `# 表现型孩子的性格心理ABC_## 奖罚分明` 等 28 条旧标题；不存在 body 为单行 `第X章` 的切片；chunk_id `#0000–#0287` 连续；无 0 长度正文。
  - 参考：2026-12-29 用同一份 `_new.md` 离线模拟已得到「提升 2 条标题、289→288、丢弃 `#0235`、面对表现型 13 / 面对思考型 15、旧标题残留 0」，实现后应与之一致（切片确定，不含随机性）。

### 用例 7（纯函数）：`step_3b_drop_chapter_title_residue`

- 合成 4 类 chunk：① 首行标题 + 单行 `第十章 …`（丢弃）；② 首行标题 + 带句号短句（保留，如 `#0254/#0282` 形态）；③ 首行标题 + 单行 `第十章 …` + 含 `![x](u)`（保留）；④ 首行标题 + 两行正文且首行 `第十章…`（保留）；断言 kept/dropped 与日志；全被丢时 `ValueError("切片过滤后为空")`。

### 用例 8（真实，重导端到端）

- 备份 `eval/qa_result.csv` → `eval/qa_result_before_ac.csv`。
- 启动 8000（若未启动）；`POST /upload` 上传 `doc/儿童性格心理学.pdf`；轮询 `/status/{task_id}` 至 `completed`（记录 task_id、总耗时、`done_tasks`、日志中的切分计划/合并摘要）。
- Milvus 核对：`file_title=儿童性格心理学` 288 条、chunk_id `#0000–#0287` 连续、§4.2 表中 title 断言全部满足；`parenting_docs` 3 条、`儿童性格心理学.chunk_count=288`、元数据字段与基线一致（差异记录）；其他 2 篇 chunks 分别 9、6；MinIO `raw/{task_id}/儿童性格心理学.pdf` 与 20 张图存在；抽查 1 条 chunk 图片 URL 可访问（200）。

### 用例 9（真实，下游回归）

- 起 8001：`GET /contents` 200、`total=3`；`GET /contents/儿童性格心理学` 200、`doc.chunk_count=288 == len(chunks)`、排序 `(part, chunk_id)` 升序、响应不含 `dense_vector/sparse_vector/file_title`；`POST /query {"query":"面对表现型孩子有哪些教养建议？","is_stream":false}` 200、`intent=parenting_qa`、五段齐全、sources 非空且含 `儿童性格心理学`。结束后停服务。

### 用例 10（真实，评估重跑与对比）

- `uv run python eval/eval.py`（全量 10 题）→ 新 `eval/qa_result.csv`；与 `qa_result_before_ac.csv` 逐题对比 5 指标、答案字数；在验收记录给出前后对比表与均值；空值题如实标注。

### 用例 11（规范/静态）

- `python -m py_compile` 通过；无 `print(`；`node_document_split` 保留 `@node_log` + 7 步 TODO，两个新函数均有 `@step_log`；改动范围仅 §6.2 两个文件 + 运行产物；无新增依赖/环境变量；`git status` 清单记录。

### 用例 12（真实，检索抽查，可选但建议）

- 对 Q6 跑 `query_app.invoke`（session `m2a_q6_check`），打印 rerank 前 10 的 `chunk_id / title / __rerank_score__`：确认出现 `# 面对表现型孩子，聪明父母教养有妙招_## …` 的正文建议块（奖罚分明/循序渐进/肯定孩子/消防员/交朋友 等至少 2 个）；对 Q1 同样打印前 10，确认目录/序言/结果分析仍在。只记录、不调阈值。

---

## 10. 待确认问题（Q1–Q10，默认结论供审核）

| # | 主题 | 默认结论 |
|---|---|---|
| Q1 | 答案结构 | 保留五段标题，不适用的部分写“暂无”（不删板块，兼容 M2 用例 1） |
| Q2 | 题型判断方式 | 纯 prompt 约束（LLM 自行判断事实/列举型 vs 咨询型）；不新增 state 字段、不新增节点、不改 intent 枚举 |
| Q3 | 长度与来源 | 全文一般 ≤ 500 字（验收放宽到 ≤ 600 字）；【参考来源】只列用到的、最多 3 条 |
| Q4 | 标题归一化范围 | `#{2,6}` 级、`面对…孩子[，,]…妙招` → `#`；围栏代码块内不处理；只改内存 md、不回写文件 |
| Q5 | 残片过滤范围 | 剥掉首行标题后仅 1 行非空、`^第[一二三四五六七八九十百零〇两0-9]+章`、< 50 字、无 `![` → 丢弃；空结果抛 `ValueError("切片过滤后为空")` |
| Q6 | 代码落点 | 两个新函数与 3 个常量放 `node_document_split.py` 内（不新建 utils 模块、不新建节点） |
| Q7 | 本次不做 | 不新增总览 chunk、不改重排阈值/`query_constants.py`、不改 `query_confirm.prompt`（方向①另批）、不改切片算法本体 |
| Q8 | 重导方式 | 用现有 `POST /upload` 上传整本 PDF（同 `file_title` 幂等先删后插）；不写单独重导脚本；旧 MinIO 对象不清理 |
| Q9 | 评估留痕 | 先备份 `eval/qa_result.csv` → `eval/qa_result_before_ac.csv`；新结果写 `eval/qa_result.csv`；前后对比表回填本 SPEC 验收记录；不改 `eval.py` |
| Q10 | 文档同步 | 冻结后登记 `docs/00-决策记录.md` D24；`CLAUDE.md` 决策记录范围与文档地图加 M2A；`dev-conventions` 增 §21（答案精细度 + 切片标题归一化/残片过滤）与 §14 自检；不改 M1/M1A/M2/M3 SPEC 正文 |

**审核结论（2026-12-29）**：Q1–Q10 全部采用默认结论，用户确认「全部默认，冻结成 v1.0」；已登记 `docs/00-决策记录.md` D24。实现依据为附录 A 实施指令。

---

## 附录 A：给 Claude Code 的实施指令（可直接粘贴到 Claude Code）

> 使用前确认：项目在 `D:\Project\project_02\parenting_brain`；本 SPEC 已审核冻结为 v1.0；虚拟机已开机（Milvus/MinIO/Mongo 可用）、MinerU/VLM/百炼配置可用。进入项目根后用 plan 模式先读文档再动手。

```text
请先阅读以下文档，再开始实现 M2A 答案精细度与切片修复：
1. .claude/skills/dev-conventions/SKILL.md（开发规范，必须遵守）
2. docs/03-SPEC-M2A-答案精细度与切片修复.md（本次实现依据，含新 prompt 全文/常量/伪代码/验收用例）
3. docs/03-SPEC-M2-检索问答链路.md（§A2 answer_out.prompt 旧版）与 docs/03-SPEC-M1-内容导入链路.md（§3.3 node_document_split 现有行为）
4. 现有代码：common/prompt/answer_out.prompt、processor/import_processor/nodes/node_document_split.py、utils/load_prompt.py

本次只改两个文件 + 一次重导 + 一次评估重跑：
1) common/prompt/answer_out.prompt 按 SPEC §3.1 全文替换（只保留 {context}/{history}/{question} 三个占位符，不得出现其他花括号；保留五段结构）；
2) processor/import_processor/nodes/node_document_split.py：顶部新增 MAJOR_SECTION_HEADING_PATTERN / CHAPTER_TITLE_LINE_PATTERN / RESIDUE_MAX_BODY_CHARS；新增 step_1b_normalize_chapter_headings（@step_log，跳过 ```/~~~ 围栏）与 step_3b_drop_chapter_title_residue（@step_log，剥首行标题后单行第X章 <50 字且无 ![ 则丢弃，空结果抛 ValueError("切片过滤后为空")）；node_document_split 保留 @node_log 与 7 步 TODO 风格，在 step_1 后、step_2 前调用 step_1b，在 step_3 后、step_4 前调用 step_3b；不改 step_1–step_5 既有行为；
3) 按 SPEC §9 用例 1–12 逐条自测：用例 1/5/6/7/11 本地执行（用例 6 用 output/20261229/48c2d74f560b4757/儿童性格心理学/儿童性格心理学_new.md，不调 MinerU/Embedding、不覆盖原 json）；用例 2/3/4 真实调用 query_app（需要 8001 依赖可用，不启 8001 也可直接 invoke 图）；用例 8 重导：先 cp eval/qa_result.csv eval/qa_result_before_ac.csv，启动 8000 后 POST /upload 上传 doc/儿童性格心理学.pdf，轮询 /status/{task_id} 至 completed，核对 Milvus/MinIO/docs；用例 9 起 8001 回归后停服务；用例 10 重跑 uv run python eval/eval.py；用例 12 抽查 Q1/Q6 rerank 前 10；
4) 把每条用例的结果、证据摘要（task_id/耗时/日志关键行/查询结果/指标数字）与日期回填到 docs/03-SPEC-M2A-答案精细度与切片修复.md 的「验收记录」表（10 题前后指标对比表也写进去），不得虚报。
要求：
- 不改 api/、page/、processor/query_processor/**、processor/import_processor/{main_graph.py,state.py}、其他导入节点、utils/**、common/config/**、common/constants/**、其他 prompt、eval/eval.py、eval/qa.csv、已冻结 SPEC、.claude/skills/**；不新增依赖/环境变量/节点；不改 .env；
- 禁止 print；日志走 common.logging.logger；保留 @node_log/7 步 TODO/@step_log 规范；
- 重导后若 288 条不符或 title 修复未生效，先停下来报告证据，不要改切片算法本体或强行入库；
- 验收记录不得虚报：mock 写「部分验证（mock）」，未真实执行写「待执行（未验证）」并注明原因；
- 完成后 python -m py_compile 检查修改文件，列出 git status / git diff --stat 与验收结果；不确定的地方先问我，不要擅自改 docs/ 已审核文档与 .claude/skills/。
```

---

## 验收记录（实现后回填）

> 回填规则：Claude Code 每跑完一条用例，把结果、证据摘要（日志/输出/查询结果/耗时）和日期填入下表；全部通过（或如实标注 mock/待执行）后，再更新 `docs/00-决策记录.md`（D24）并沉淀 `dev-conventions` skill。

| 用例 | 结果（通过/失败/待执行/部分验证） | 证据（日志/输出摘要） | 日期 |
|---|---|---|---|
| 用例 1 | 通过 | `load_prompt("answer_out", context="C", history="H", question="Q")` 渲染成功（len=801）；prompt 仅出现 `{context}`/`{history}`/`{question}` 三个花括号占位符；含五段标题、“暂无”、“1～3”、“500”、“最多 3 条”约束。 | 2026-12-29 |
| 用例 2 | 通过 | `m2a_q1` 真实调用 `query_app`：五段齐全、`len=183`；【详细解释】直接给出表现型（红色）/思考型（蓝色）/指导型（黄色）/亲切型（绿色）；【方法建议】【沟通话术】【注意事项】均为“暂无”；参考来源 3 条。 | 2026-12-29 |
| 用例 3 | 失败 | `m2a_q6` 真实调用：五段齐全、`len=590`；但【方法建议】【沟通话术】【注意事项】均被模型展开而非“暂无”，且【详细解释】只列出 5 条建议，遗漏“奖罚分明，让孩子明白对错”。（重新评估中的 Q6 答案 683 字同样未按列举型裁剪，遗漏该建议。） | 2026-12-29 |
| 用例 4 | 通过 | `m2a_consult`（3-6岁孩子发脾气怎么办？）真实调用：五段齐全、`len=556`；【方法建议】分点非空、【沟通话术】含引号话术、【注意事项】非空，来源 5 条，`intent=parenting_qa`。 | 2026-12-29 |
| 用例 5 | 通过 | 合成 8 行覆盖 `##/###` 面对…孩子…妙招、已 `#` 保持不变、普通标题不变、围栏内干扰保持不变；输出逐行符合期望，日志 `标题层级归一化：提升 3 个章节标题为一级标题`，二次调用结果一致（幂等）。 | 2026-12-29 |
| 用例 6 | 通过 | 使用 `output/20261229/48c2d74f560b4757/儿童性格心理学/儿童性格心理学_new.md` 离线执行（json 写临时目录、未改原目录）：289→288 条；title 含“面对表现型孩子”13 条、“面对思考型孩子”15 条；28 条教养建议旧标题残留 0；章标题残片 0；`#0000–#0287` 连续；空正文 0。 | 2026-12-29 |
| 用例 7 | 通过 | 合成 4 类 chunk：`# 标题 + 单行第十章…` 被丢弃；句号短句、含图片、两行正文保留；全为残片时抛 `ValueError("切片过滤后为空")`。 | 2026-12-29 |
| 用例 8 | 通过 | 旧评估已备份为 `eval/qa_result_before_ac.csv`；重导 task `ebf76ac7c4a34e4e`，总耗时约 621.5s，`completed`；日志合并 `片数=2，字符数=122332，图片数=20`、切分提升 2、残片丢弃 1、`文档切分完成，共 288 个切片`、`导入向量库完成：儿童性格心理学，chunk 数量=288`；Milvus 288 条 `#0000–#0287` 连续，面对表现型 13 / 面对思考型 15，28 条旧教养建议标题 0，章标题残片 0；`parenting_docs` 3 条且该书 `chunk_count=288`、元数据字段与基线一致；其他两篇 9/6 不变；MinIO `raw/ebf76ac7c4a34e4e/儿童性格心理学.pdf` 与 20 张图存在，图片 URL 抽查 HTTP 200。 | 2026-12-29 |
| 用例 9 | 通过 | 8001 `GET /contents` → 200、total=3（含 `儿童性格心理学`）；详情 → 200、`doc.chunk_count=288 == len(chunks)`、按 `(part,chunk_id)` 升序、无 `dense_vector/sparse_vector/file_title`；`POST /query("面对表现型孩子有哪些教养建议？", is_stream=false)` → 200、`intent=parenting_qa`、答案 619 字五段齐全、sources=5 且全为 `儿童性格心理学`；服务已停止。 | 2026-12-29 |
| 用例 10 | 通过 | `uv run python eval/eval.py` 全量 10 题完成（约 9 分钟），新结果写入 `eval/qa_result.csv`，旧结果保留在 `eval/qa_result_before_ac.csv`；逐题与均值对比见下方表。 | 2026-12-29 |
| 用例 11 | 通过 | `python -m py_compile` 通过、无 `print(`；`node_document_split` 保留 `@node_log` 与 7 个 TODO，两个新函数均有 `@step_log`；代码改动仅 `common/prompt/answer_out.prompt`、`processor/import_processor/nodes/node_document_split.py`；无新增依赖/环境变量；运行产物为本 SPEC 验收记录、`eval/qa_result_before_ac.csv`、`eval/qa_result.csv`。 | 2026-12-29 |
| 用例 12 | 通过 | Q6 rerank 前 10 中前 6 条为 `# 面对表现型孩子，聪明父母教养有妙招_## …` 正文建议块（循序渐进/性格优势/肯定孩子/做朋友/消防员等，分数 0.9842–0.9923）；Q1 前 10 含 `儿童性格心理学_## 目 录_1(#0002, 0.7621)`、`序言_1(#0007, 0.7406)`、`表现型孩子的性格心理ABC_## 结果分析(#0040, 0.8755)` 等。 | 2026-12-29 |

### 评估前后对比（用例 10）

| 指标 | 10 题均值（旧，9 条有效） | 10 题均值（新，9 条有效） | Q1 旧 → 新 | Q6 旧 → 新 |
|---|---|---|---|---|
| faithfulness | 0.9580 | 0.8671 | 0.9474 → 1.0000 | 0.9524 → 0.9394 |
| answer_relevancy | 0.8002 | 0.8051 | 0.8969 → 0.8212 | 0.7218 → 0.6900 |
| context_precision | 0.7224 | 0.6960 | 0.3833 → 0.3373 | 0.6429 → 0.7000 |
| context_recall | 0.8333 | 0.8333 | 1.0000 → 1.0000 | 0.8333 → 0.8333 |
| answer_correctness | 0.6052 | 0.6494 | 0.3927 → 0.9682 | 0.2955 → 0.3824 |
| 答案字数（Q1 / Q6） | — | — | 641 → 209 | 820 → 683 |

> 空值说明：旧评估仅 Q8 五项为空（9 条有效）；新评估仅 Q7 五项为空（context 长度 0，9 条有效）；均值按有效题计算。

#### 10 题逐题对比（旧 → 新，指标 / 答案字数）

| 题 | faithfulness | answer_relevancy | context_precision | context_recall | answer_correctness | 字数 |
|---|---|---|---|---|---|---|
| Q1 | 0.9474 → 1.0000 | 0.8969 → 0.8212 | 0.3833 → 0.3373 | 1.0000 → 1.0000 | 0.3927 → 0.9682 | 641 → 209 |
| Q2 | 0.9706 → 1.0000 | 0.8073 → 0.8219 | 0.9750 → 0.9765 | 1.0000 → 1.0000 | 0.8213 → 0.8604 | 1104 → 329 |
| Q3 | 1.0000 → 1.0000 | 0.7789 → 0.8299 | 1.0000 → 1.0000 | 1.0000 → 1.0000 | 0.6025 → 0.8244 | 688 → 266 |
| Q4 | 0.9615 → 0.9412 | 0.7076 → 0.6617 | 1.0000 → 1.0000 | 1.0000 → 1.0000 | 0.7771 → 0.7396 | 801 → 208 |
| Q5 | 0.9500 → 0.8750 | 0.8186 → 0.8203 | 1.0000 → 1.0000 | 1.0000 → 1.0000 | 0.9004 → 0.6259 | 1103 → 284 |
| Q6 | 0.9524 → 0.9394 | 0.7218 → 0.6900 | 0.6429 → 0.7000 | 0.8333 → 0.8333 | 0.2955 → 0.3824 | 820 → 683 |
| Q7 | 1.0000 → — | 0.7804 → — | 1.0000 → — | 1.0000 → — | 0.8563 → — | 765 → 62 |
| Q8 | — → 0.9231 | — → 0.9773 | — → 1.0000 | — → 1.0000 | — → 0.4838 | 62 → 557 |
| Q9 | 1.0000 → 1.0000 | 0.8338 → 0.8860 | 0.2500 → 0.2500 | 0.6667 → 0.6667 | 0.3594 → 0.3936 | 975 → 609 |
| Q10 | 0.8400 → 0.1250 | 0.8563 → 0.7376 | 0.2500 → 0.0000 | 0.0000 → 0.0000 | 0.4412 → 0.5660 | 811 → 253 |

### 验收结论（2026-12-29，部分通过）

- **结果**：12 条用例中 11 条通过、1 条失败（用例 3）。用户确认「M2A 按部分通过验收」，登记 `docs/00-决策记录.md` **D25**；代码不回滚。
- **达成**：G2/G3/G4（切片标题归一化、残片过滤、整本重导）全部通过——288 条连续 `#0000–#0287`、面对表现型 13 / 面对思考型 15、旧标题残留 0、残片 0、`docs.chunk_count=288`、另两篇 9/6 不变；G5 评估重跑与对比完成。G1（答案精细度）部分达成：Q1 correctness 0.3927→0.9682（字数 641→209）、Q2 0.8213→0.8604、Q3 0.6025→0.8244。
- **均值口径修正（重要）**：旧评估 9 条有效缺 Q8、新评估 9 条有效缺 Q7，两次「9 条均值」**不是同题集**，不可直接比较。按共同 8 题（Q1–Q6、Q9、Q10）重算：

| 指标 | 旧（共同 8 题） | 新（共同 8 题） | 变化 |
|---|---|---|---|
| faithfulness | 0.9527 | 0.8601 | ↓ |
| answer_relevancy | 0.8026 | 0.7836 | ↓ 微 |
| context_precision | 0.6876 | 0.6580 | ↓ 微 |
| context_recall | 0.8125 | 0.8125 | 持平 |
| answer_correctness | 0.5738 | 0.6701 | ↑ 明显 |

- **已知问题（转 M2B 或后续批次）**：
  1. 用例 3 失败：列举型 Q6 的【方法建议】【沟通话术】【注意事项】被展开而非“暂无”（LLM 对裁剪规则遵从不足）→ M2B 用硬措辞 + 输出前自检修。
  2. Q6 遗漏“奖罚分明，让孩子明白对错”：`#0065`/`#0066` 在库（标题已修复），但未进 Q6 的 RRF 前 10，上下文只有 5 个建议块 → **召回/排序问题，不是答案编造**；重排阈值与召回数量调参另批。
  3. Q4/Q5 过度压缩：Q5 correctness 0.9004→0.6259（1103→284 字，“做事慢/怕批评/受指责即退让”等要点被省略）→ M2B 要求列全要点并放宽列举型字数。
  4. Q7 新评估为空（旧 Q8 为空）：`query_confirm` 本轮对 Q7 抽出 `problem_type=亲子沟通, content_type=育儿建议`，而全书 `content_type=知识科普` → 0 命中走 `no_result_fallback`；Q8 本轮 filters 全 None 反而通过 → **content_type 抽取抖动**，M2B 方向①。
  5. Q10 faithfulness 0.84→0.125：过滤 `problem_type=情绪管理, content_type=育儿建议` 只召回《孩子发脾气时的家庭应对方法》4 块（411 字），答案仍写“3—7 岁认知发展”等参考内容没有的事实 → M2B 方向① + prompt 禁止补写。
- **后续**：`docs/03-SPEC-M2B-过滤降级与答案裁剪.md`（方向① + Q6/列举型 prompt v1.2）承接问题 1、3、4、5；问题 2 留待重排/召回调参批次。
