# SPEC - M2B 过滤降级与答案裁剪（v1.0 已审核冻结）

| 项 | 内容 |
|---|---|
| 模块编号 | M2B（M2 检索问答链路的第二批增量优化，承接 M2A 遗留问题） |
| 模块名称 | 方向①：`query_confirm.prompt` 的 `content_type` 约束 + 检索 0 命中去 `content_type` 降级重查；Q6/列举型：`answer_out.prompt` v1.2 硬措辞与自检 |
| 文档版本 | v1.0（已审核冻结，2026-12-29） |
| 日期 | 2026-12-29 |
| 状态 | 已审核冻结（Q1–Q10 全部默认，D26）→ 作为 Claude Code + DeepSeek 的实现依据；实现后回填验收结果 |
| 依赖 | M1 / M1A / M2 / M3 / M2A 已实现（M2A 部分通过，D25）；库内 3 篇文档 / 303 条切片（288 + 6 + 9）；`eval/eval.py`、`eval/qa.csv`、`eval/qa_result.csv`（M2A 后基线）；Milvus / MinIO / 百炼可用 |
| 参考 | `docs/03-SPEC-M2A-答案精细度与切片修复.md` §验收结论（D25 已知问题 1/3/4/5）；`docs/03-SPEC-M2-检索问答链路.md` §A1/§A2；2026-12-29 日志中 `eval_7`/`eval_8`/`eval_10` 的 filters |
| 下一步 | 附录 A 交 Claude Code + DeepSeek 实施 → 重跑评估 → 回填验收 → 登记 D27（验收状态）并沉淀 dev-conventions |

> 范围一句话：**方向①（过滤）= 让 `content_type` 默认不填 + 带过滤 0 命中时去掉 `content_type` 重查一次**，救回被整本筛掉的 Q7/Q10；**Q6（答案）= `answer_out.prompt` v1.2**，用硬措辞 + 输出前自检让列举型三节只写“暂无”，同时要求列全要点、放宽列举型字数、禁止补写参考内容外的事实。**不动重排阈值、召回数量、切片、图结构。**

---

## 0. 背景与诊断依据（M2A 验收后实测）

M2A（D25）12 条用例 11 通过、用例 3 失败。剩余 4 个问题的实测证据：

| # | 问题 | 实测证据 | 归因 |
|---|---|---|---|
| P1 | Q6 列举型三节未写“暂无” | `m2a_q6` 答案 590 字：【方法建议】5 条、【沟通话术】3 句、【注意事项】4 条全展开；重跑评估的 Q6 答案 683 字同样展开 | `answer_out.prompt` v1.1 的“按题型裁剪”措辞不够硬，LLM 遵从不足 |
| P2 | Q4/Q5 过度压缩 | Q5 correctness 0.9004→0.6259，字数 1103→284；新答案省略了“做事节奏慢、依赖外部推动、害怕被批评、受指责立即退让”等参考内容里的要点 | “全文 ≤500 字”与“列全要点”冲突，模型选择压字数 |
| P3 | Q7 本轮 0 命中（旧轮 Q8 为空） | 日志 15:01:19 `[eval_7] filters={'age_group': None, 'problem_type': '亲子沟通', 'content_type': '育儿建议'}` → 0 命中走 `no_result_fallback`（context 长度 0）；旧轮 12:26 `[eval_7] filters` 全 None 时正常；本轮 `[eval_8] filters` 全 None 反而通过 | `content_type` 是**文档级精确匹配**（不并入「通用」），全书 `content_type=知识科普`，一旦被推断成 `育儿建议` 整本被筛掉；且 LLM 抽取有抖动 |
| P4 | Q10 faithfulness 0.84→0.125 | 本轮 `[eval_10] filters={'problem_type': '情绪管理', 'content_type': '育儿建议'}` → 只召回《孩子发脾气时的家庭应对方法》4 块（411 字）；答案却写“尤其在 3—7 岁阶段，由于认知发展尚未成熟……”（参考内容里没有） | 过滤给错文档 + prompt 的“不得编造”没兜住 |

另记（**本批不修**）：Q6 遗漏“奖罚分明，让孩子明白对错”——`#0065`/`#0066` 在库且标题已修复，但未进 Q6 的 RRF 前 10（上下文只有 5 个建议块）。这是召回/排序问题，需重排阈值或召回数量调参，另批处理。

M2A 后基线（`eval/qa_result.csv`，共同 8 题 Q1–Q6/Q9/Q10 均值）：faithfulness 0.8601、answer_relevancy 0.7836、context_precision 0.6580、context_recall 0.8125、answer_correctness 0.6701；Q7 五项为空、Q8 有值。

相关块定位（重导后实测，库内共 303 条 = 288 + 6 + 9）：Q6“奖罚分明”`#0065`/`#0066`；Q7“人前不教子，保护孩子的名誉和自尊”`#0101`/`#0102`；Q8“通过言传身教，让孩子真诚地认错和道歉”`#0142`/`#0143`；Q10“弄清孩子为何说谎，了解原因比责骂更重要”`#0228`/`#0229`。这些块都在库，Q7/Q10 拿不到纯粹是 `content_type` 过滤所致。

---

## 1. 模块目标与边界

### 1.1 做什么（MVP 必须）

| # | 目标 | 验收口径（见 §9） |
|---|---|---|
| G1 | `query_confirm.prompt` v1.1：`content_type` **默认 null**，只有用户明确点名内容形态时才填；`problem_type` 不为“书中总览/列举类”问题推断；`age_group` 规则不变 | §3.1；用例 2、3 |
| G2 | 检索 0 命中降级：`milvus_utils` 新增 `hybrid_search_with_filter_fallback`，带 `content_type` 且 0 命中时去掉 `content_type` 重查一次（复用已生成向量），两路检索节点复用 | §3.2、§3.3；用例 4、5 |
| G3 | `answer_out.prompt` v1.2：列举型/事实型三节正文**只允许“暂无”两个字**；【详细解释】列全参考内容中的并列条目；列举型字数放宽 ≤700；禁止补写参考内容外事实；输出前自检 | §3.4；用例 8、9、10 |
| G4 | 重跑全量 10 题评估（先备份），要求 10 题 context 全部非空，产出同题集对比表 | §3.5；用例 12 |

### 1.2 不做什么（划清边界）

- **不改重排与召回参数**：`node_rerank.py`、`node_rrf.py`、`common/constants/query_constants.py` 的 `RETRIEVAL_TOP_K` / `RRF_*` / `RERANK_*` 全部不动（Q6“奖罚分明”未进前 10 另批）。
- **不改图结构与 state**：`main_graph.py`、`state.py` 不改；不新增节点、不新增 state 字段（降级只写日志）。
- **不改切片与导入**：`processor/import_processor/**`、`utils/pdf_split_utils.py` 不动；不重导文档。
- **不改接口与页面**：`api/**`、`page/**` 不动；SSE 事件、`/query` 响应结构不变。
- **不改 `eval/eval.py`、`eval/qa.csv`**（只重跑、只备份旧结果）。
- **不改 `hyde_prompt.prompt`、`rerank_text_refine.prompt`、三个兜底话术 prompt**。
- **不改 M1 / M1A / M2 / M3 / M2A 已冻结 SPEC 正文**；本 SPEC 是增量依据，验收记录回填在本 SPEC。
- **不新增依赖、不新增环境变量、不改 `.env`**。
- **不对 `age_group` / `problem_type` 做降级**（它们并入「通用」，误杀概率低；只降 `content_type`）。

### 1.3 改动点图

```text
【方向①-1 过滤抽取】
common/prompt/query_confirm.prompt（重写第 4 条 filters 规则）
   └─ node_query_confirm（不改：parse_confirm_result 仍按枚举白名单校验）

【方向①-2 过滤降级】
utils/clients/milvus_utils.py
   ├─ _parse_search_hits(response, retrieval_source)          新增（抽出两节点重复的解析）
   ├─ _search_and_parse(dense, sparse, expr, limit, source)   新增（内部）
   └─ hybrid_search_with_filter_fallback(...)                 新增（0 命中去 content_type 重查 1 次）
        ├─ node_search_embedding.select_chunks_in_milvus      改为调用它（向量化仍在本节点）
        └─ node_search_embedding_hyde.select_chunks_in_milvus 改为调用它（HyDE 文本拼接不变）

【Q6 答案裁剪】
common/prompt/answer_out.prompt（重写为 v1.2）
   └─ node_answer_output（不改，仍按 context/history/question 三变量渲染）

【评估（运行步骤）】
eval/qa_result.csv → 备份 eval/qa_result_before_m2b.csv → uv run python eval/eval.py → 新结果 → 同题集对比表
```

---

## 2. 核心流程

### 2.1 意图确认与过滤抽取（G1，节点不改）

| 步 | 动作 |
|---|---|
| 1 | `node_query_confirm` 照原流程：校验 → 读历史 → `call_llm_confirm`（渲染新 prompt）→ `parse_confirm_result`（枚举白名单校验不变）→ 写 state |
| 2 | 新 prompt 让 `content_type` 默认 null；`problem_type` 只在明确问题场景时填；总览/列举类问题两者都 null |
| 3 | LLM 失败重试 1 次后降级（`parenting_qa` + 原问 + filters 全 None）逻辑不变 |

### 2.2 检索与降级（G2）

| 步 | 动作 | 写入 |
|---|---|---|
| 1 | 节点 `validate_and_get_data` 取 `rewritten_query`、`filters`（不变） | — |
| 2 | 节点生成向量：普通路 `generate_embeddings([rewritten_query])`；HyDE 路先 `call_llm_hyde`，再 `generate_embeddings([f"问题:{q}\n假设性回答:{hyde}"])`（不变） | — |
| 3 | 调 `hybrid_search_with_filter_fallback(dense, sparse, filters, retrieval_source)`：`expr = build_filter_expr(filters)` → 检索 → 解析 hits | — |
| 4 | hits 非空 → 直接返回；hits 为空且 `filters.content_type` 非空 → `relaxed = {**filters, "content_type": None}`，`expr2 = build_filter_expr(relaxed)`，**用同一份 dense/sparse 再查一次**，`logger.warning` 记降级 | 返回 hits（可能仍空） |
| 5 | hits 为空且无 `content_type` → 不重查，`logger.warning` 记无结果，返回 `[]` | — |
| 6 | 节点写回本路字段（`{"embedding_chunks": chunks}` / `{"hyde_embedding_chunks": chunks}`），保留原日志“普通混合检索命中 N 条”/“HyDE 混合检索命中 N 条” | state 本路字段 |
| 7 | 后续 RRF → rerank → answer 全不变；两路都空仍走 `no_result_fallback`（不调 LLM） | — |

### 2.3 答案生成（G3，节点不改）

| 步 | 动作 |
|---|---|
| 1 | `load_prompt("answer_out", context=..., history=..., question=...)` 渲染 v1.2（变量名/个数不变） |
| 2 | LLM 先判题型 → 列举型/事实型：【详细解释】列全要点，三节只写“暂无”；咨询型：五段实质内容 |
| 3 | 输出前自检（prompt 第 8 条）：三节是否只有“暂无”、是否有参考内容外事实、要点是否列全 |
| 4 | 流式/非流式、`sources`、`image_urls`、`prompt`、历史写入、SSE 全不变 |

---

## 3. 核心处理逻辑

### 3.1 G1：`common/prompt/query_confirm.prompt` 新全文（v1.1）

```text
你是育儿知识库系统的查询理解助手。请根据【历史会话】和【当前用户问题】完成四件事：
1. 判断意图 intent：
   - parenting_qa：与育儿、亲子沟通、儿童成长、家庭教育相关的问题；
   - high_risk：涉及自伤/自杀、虐待/家暴、性侵/不当接触、严重医疗急症（误服、窒息、重伤等）或其他危及人身安全的情况；
   - out_of_scope：与育儿无关的闲聊、常识、娱乐、商业等无关问题。
2. 如果 intent 为 high_risk，给出 risk_type：self_harm / abuse / sexual_abuse / medical_emergency / other；否则 risk_type 为空字符串 ""。
3. 结合【历史会话】改写【当前用户问题】为 rewritten_query：补全省略的主语和指代（如"这个年龄""那怎么办"），使其成为独立、完整、适合检索的问题；不要改变用户原意，不要添加用户未提到的条件。
4. 抽取检索过滤条件 filters，只填用户明确提到的值，未提到一律填 null；取值必须严格使用下列枚举：
   - age_group：["0-3岁", "3-6岁", "6-12岁", "12+岁", "通用", "其他"]；只有用户明确说出年龄段才填（"3到6岁"归一为"3-6岁"），否则 null。
   - problem_type：["情绪管理", "行为引导", "学习能力", "社交能力", "亲子沟通", "通用", "其他"]；只有用户明确描述具体问题场景才填："发脾气、哭闹、生气、情绪失控"→情绪管理；"说谎、不肯认错、任性、打人"→行为引导；"写作业、注意力、学习"→学习能力；"交朋友、被孤立、同伴冲突"→社交能力；"不愿沟通、顶嘴、亲子对话"→亲子沟通。问"书中/这本书/作者提出/分为哪几类/有哪些教养建议/有什么特点"这类总览或列举问题时，problem_type 一律 null，不要推断。
   - content_type：["育儿建议", "专家文章", "亲子案例", "沟通话术", "知识科普", "其他"]；默认一律 null。只有用户明确点名要某种内容形态时才填，且只填对应值："育儿建议清单/建议清单/给我一份育儿建议"→育儿建议；"专家文章/文章"→专家文章；"亲子案例/案例/案例故事"→亲子案例；"沟通话术/话术"→沟通话术；"知识科普/科普"→知识科普。禁止根据问题主题推断 content_type："教养建议/教育建议/教育方法/怎么引导/为什么/书中提出"等一律 null；不要因为问题看起来像"建议类"就填"育儿建议"。
   没有明确提及就填 null，不要猜测。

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

要点：
- 占位符仍只有 `{history_text}`、`{query}`；输出示例的大括号保持双写 `{{ }}`（`load_prompt` 用 `str.format`，D16）。
- 第 1/2/3 条与输出格式**逐字保留**，只重写第 4 条；`parse_confirm_result` 的枚举白名单校验不改，非法值仍被丢弃为 None。
- 关键取舍：`content_type` 从“可推断”改为“明确点名才填”，宁可少过滤（召回全库）也不要整本筛掉；`problem_type` 仍允许场景推断（它并入「通用」，不会误杀整本书）。

### 3.2 G2：`utils/clients/milvus_utils.py` 新增函数

**新增 import**：`from common.constants.query_constants import CHUNK_OUTPUT_FIELDS, RETRIEVAL_TOP_K`（原来只 import `CHUNK_OUTPUT_FIELDS`）。

| 函数 | 签名 | 说明 |
|---|---|---|
| `_parse_search_hits` | `(response, retrieval_source: str) -> list[dict]` | 把两节点里重复的命中解析抽出来：`entity` 拷贝、`chunk_id` 兜底 `str(item["id"])`、`score=float(distance)`、`retrieval_source`、`part` 转 int（失败置 1）；空响应返回 `[]` |
| `_search_and_parse` | `(dense_vector, sparse_vector, expr, limit: int, retrieval_source: str) -> list[dict]` | `create_hybrid_search_requests(...)` → `hybrid_search(client=get_milvus_client(), collection_name=milvus_config.chunks_collection, reqs=..., ranker_weights=HYBRID_WEIGHTS, norm_score=True, limit=limit, output_fields=list(CHUNK_OUTPUT_FIELDS))` → `_parse_search_hits` |
| `hybrid_search_with_filter_fallback` | `(dense_vector, sparse_vector, filters, retrieval_source: str, limit: int = RETRIEVAL_TOP_K) -> list[dict]` | 见下方规则 |

`HYBRID_WEIGHTS` 也从 `query_constants` import（与两节点现用值一致 `(0.5, 0.5)`）。

**降级规则**：
1. `expr = build_filter_expr(filters)`；`hits = _search_and_parse(..., expr, ...)`。
2. `hits` 非空 → 返回 `hits`（不降级）。
3. `hits` 为空：取 `content_type = (filters or {}).get("content_type")`。
   - 为空/None → `logger.warning(f"混合检索无结果：expr={expr}，retrieval_source={retrieval_source}")`，返回 `[]`（**只查一次**）。
   - 非空 → `relaxed = dict(filters or {}); relaxed["content_type"] = None`；`relaxed_expr = build_filter_expr(relaxed)`；`logger.warning(f"过滤降级：content_type={content_type} 无命中，去除 content_type 重查（expr={expr} → {relaxed_expr}，retrieval_source={retrieval_source}）")`；用**同一份 dense/sparse** 再 `_search_and_parse` 一次；`logger.info(f"过滤降级后命中 {len(hits)} 条（retrieval_source={retrieval_source}）")`；返回结果（可能仍为 `[]`）。
4. **最多重查 1 次**；不递归、不对 `age_group`/`problem_type` 降级；不修改入参 `filters`（用拷贝）；不写 state。
5. `build_filter_expr` / `hybrid_search` / `create_hybrid_search_requests` 既有行为与签名不改；M3 的 `list_doc_metadata` / `get_doc_metadata` / `list_doc_chunks` 不动。

### 3.3 G2：两路检索节点改造（只改 `select_chunks_in_milvus` 内部）

`node_search_embedding.py`：

```python
@step_log("search_embedding.select_chunks_in_milvus")
def select_chunks_in_milvus(rewritten_query, filters):
    embedding = generate_embeddings([rewritten_query])
    hits = hybrid_search_with_filter_fallback(
        dense_vector=embedding["dense"][0],
        sparse_vector=embedding["sparse"][0],
        filters=filters,
        retrieval_source="hybrid",
    )
    logger.info(f"普通混合检索命中 {len(hits)} 条")
    return hits
```

`node_search_embedding_hyde.py`：

```python
@step_log("search_hyde.select_chunks_in_milvus")
def select_chunks_in_milvus(rewritten_query, hyde_answer, filters):
    text_to_embed = f"问题:{rewritten_query}\n假设性回答:{hyde_answer}"
    embedding = generate_embeddings([text_to_embed])
    hits = hybrid_search_with_filter_fallback(
        dense_vector=embedding["dense"][0],
        sparse_vector=embedding["sparse"][0],
        filters=filters,
        retrieval_source="hyde",
    )
    logger.info(f"HyDE 混合检索命中 {len(hits)} 条")
    return hits
```

- 两节点的 `@node_log`、7 步 TODO、`validate_and_get_data`、`call_llm_hyde`、HyDE 失败置空、`add_running_task/add_done_task`、**并行分支只返回本路字段 dict** 全部保留。
- 删除两节点内重复的 `build_filter_expr` / `create_hybrid_search_requests` / `hybrid_search` / 命中解析代码与相应 import（改为 import `hybrid_search_with_filter_fallback`）；`milvus_config`、`CHUNK_OUTPUT_FIELDS`、`HYBRID_WEIGHTS`、`RETRIEVAL_TOP_K` 若节点内不再使用则一并清理 import（不留未使用 import）。
- `generate_embeddings` 仍只在节点内调用一次 → 降级不重复向量化。

### 3.4 G3：`common/prompt/answer_out.prompt` 新全文（v1.2）

```text
你是育儿知识库的育儿助手。请严格依据【参考内容】回答【用户问题】，可结合【历史对话】理解上下文。
要求：
1. 只使用【参考内容】中的事实、方法与条目，不得编造，不得补充常识性扩展（包括年龄段、发展阶段、原因解释、数据等参考内容里没有的内容）。若【参考内容】与问题主题不符或不足以回答，在【详细解释】写"知识库中暂未找到与……直接相关的内容"，其余四节写"暂无"，不要用通用育儿常识补写。
2. 先回答再展开：【详细解释】开头先用 1～3 句话直接给出结论，再补充原因或判断。
3. 先判断题型，再决定各节内容：
   - 列举型/事实型（问"有哪些、哪几种、是什么、分为几类、有什么区别、有什么特点"等）：
     · 【详细解释】把【参考内容】中出现的每一个并列条目（分类、颜色、建议、特点等）都列出来，每条一句话、不超过 30 字；不得为了省字数省略参考内容里已有的条目；只列参考内容中真实出现的条目，不要使用"全部""共 X 条"等穷尽表述；参考内容若只是目录或标题列表，就照标题逐条列出，不得替每条补写正文。
     · 【方法建议】【沟通话术】【注意事项】三节的正文只允许出现"暂无"两个字，不得出现任何条目、句子、编号或引号话术。
   - 咨询型（问"怎么办、如何引导、应该怎么做、怎么沟通"等）：【详细解释】后按参考内容给出【方法建议】（分点、可操作）、【沟通话术】（可直接对孩子说的话，用引号标出）、【注意事项】（避免的做法、何时寻求专业帮助）；参考内容没有的写"暂无"。
4. 回答使用简体中文，温和、共情、不评判家长；结构固定为以下五个部分，没有内容的写"暂无"：
   【详细解释】说明原因与判断
   【方法建议】分点列出可操作的步骤
   【沟通话术】给家长可以直接对孩子说的话，用引号标出
   【注意事项】需要避免的做法、何时寻求专业帮助
   【参考来源】只列实际用到的资料标题，最多 3 条
5. 字数：一般不超过 500 字；列举型/事实型以"列全参考内容中的要点"为先，可放宽到不超过 700 字。不重复问题表述、不整段照抄参考内容、不输出与问题无关的寒暄。
6. 如果【参考内容】包含 Markdown 图片（![...](...)），请在相关位置保留该图片语法，不要修改 URL。
7. 涉及疾病、用药、心理诊断等问题时，只做科普性说明，提醒家长咨询医生或专业人士，不做诊断。
8. 输出前自检：①若判定为列举型/事实型，检查【方法建议】【沟通话术】【注意事项】三节是否只有"暂无"两个字，不是则改为"暂无"；②检查答案中是否有【参考内容】里找不到依据的事实，有则删除；③检查参考内容里的并列条目是否都已列出。

【参考内容】
{context}

【历史对话】
{history}

【用户问题】
{question}
```

要点：
- 占位符仍只有 `{context}`、`{history}`、`{question}`，不得出现其他花括号。
- 五段标题全部保留 → M2 用例 1“答案含五个小标题”仍成立。
- 相对 v1.1 的三处硬化：①三节“只允许出现‘暂无’两个字”（P1）；②“列全每一个并列条目 + 列举型放宽到 700 字”（P2）；③“不得补充年龄段/发展阶段等常识 + 主题不符时写暂未找到 + 输出前自检”（P4）。
- 不用“全部/共 X 条”穷尽表述：上下文只有 5 条建议时不声称列全 6 条（Q6 的“奖罚分明”缺失属召回问题，本批不修）。

### 3.5 G4：评估重跑（不改 `eval/eval.py`）

1. 备份：`cp eval/qa_result.csv eval/qa_result_before_m2b.csv`（M2A 后基线留痕；`qa_result_before_ac.csv` 保留不动）。
2. 重跑：`uv run python eval/eval.py`（全量 10 题，约 8–10 分钟，覆盖写 `eval/qa_result.csv`）。
3. 对比口径：**按共同有效题集算均值**（context 非空的题），并注明各轮空值题号；目标是本轮 10 题全部有值。逐题给 5 指标 + 答案字数前后对比。
4. 重点看：Q7 不再为空；Q10 召回到说谎相关块且 faithfulness 回升；Q6 三节“暂无”、字数 ≤700；Q5 correctness 回升（要点列全）；Q1–Q3 不退化。

---

## 4. 数据结构

### 4.1 state 与接口（不变）

`QueryGraphState` 字段、`create_query_default_state`、`/query` 请求与响应、SSE 事件、Mongo `chat_history` 结构均不变；**不新增字段记录降级**（只写日志）。

### 4.2 filters 语义（不变，抽取策略变）

`filters = {"age_group": str|None, "problem_type": str|None, "content_type": str|None}`；`build_filter_expr` 仍对 `age_group`/`problem_type` 用 `expand_filter_value` 并入「通用」，对 `content_type` 精确匹配。变化只在 LLM 抽取策略（默认 null）与 0 命中降级。

### 4.3 新增日志（验收证据点）

| 日志 | 级别 | 触发 |
|---|---|---|
| `过滤降级：content_type=… 无命中，去除 content_type 重查（expr=… → …，retrieval_source=hybrid/hyde）` | warning | 带 content_type 且 0 命中 |
| `过滤降级后命中 N 条（retrieval_source=…）` | info | 降级重查完成 |
| `混合检索无结果：expr=…，retrieval_source=…` | warning | 无 content_type 且 0 命中 |
| `普通混合检索命中 N 条` / `HyDE 混合检索命中 N 条` | info | 保留原日志 |

---

## 5. 接口与函数设计

### 5.1 `utils/clients/milvus_utils.py`（修改）

| 名称 | 类型 | 签名 | 说明 |
|---|---|---|---|
| `_parse_search_hits` | 函数 | `(response, retrieval_source: str) -> list[dict]` | 命中解析（从两节点抽出），行为与原解析逐字一致 |
| `_search_and_parse` | 函数 | `(dense_vector, sparse_vector, expr, limit: int, retrieval_source: str) -> list[dict]` | 单次检索 + 解析 |
| `hybrid_search_with_filter_fallback` | 函数 | `(dense_vector, sparse_vector, filters, retrieval_source: str, limit: int = RETRIEVAL_TOP_K) -> list[dict]` | §3.2 降级规则；最多重查 1 次 |

### 5.2 `processor/query_processor/nodes/node_search_embedding.py` / `node_search_embedding_hyde.py`（修改）

只改 `select_chunks_in_milvus` 内部实现与 import；函数名、签名、`@step_log` 名、节点主干与返回值不变。

### 5.3 `common/prompt/query_confirm.prompt` / `common/prompt/answer_out.prompt`（修改）

按 §3.1 / §3.4 全文替换（UTF-8、无 BOM、保留 `.prompt` 后缀）。

### 5.4 不改

HTTP 接口、SSE、Milvus schema、MinIO 键规则、Mongo 集合、环境变量、依赖、`query_constants.py` 数值、`node_query_confirm.py`、`node_answer_output.py`、`node_rrf.py`、`node_rerank.py`、`main_graph.py`、`state.py`。

---

## 6. 程序文件清单

### 6.1 新增

| 文件 | 说明 |
|---|---|
| `docs/03-SPEC-M2B-过滤降级与答案裁剪.md` | 本 SPEC |
| `eval/qa_result_before_m2b.csv` | 重跑前备份的 M2A 后基线（运行产物，不强制提交） |

### 6.2 修改（共 5 个代码/提示词文件）

| 文件 | 改动 |
|---|---|
| `common/prompt/query_confirm.prompt` | 第 4 条 filters 规则重写（v1.1），其余逐字保留 |
| `common/prompt/answer_out.prompt` | 全文替换为 v1.2 |
| `utils/clients/milvus_utils.py` | 新增 3 个函数 + 2 个 import（`HYBRID_WEIGHTS`、`RETRIEVAL_TOP_K`） |
| `processor/query_processor/nodes/node_search_embedding.py` | `select_chunks_in_milvus` 改为调用降级函数；清理不再使用的 import |
| `processor/query_processor/nodes/node_search_embedding_hyde.py` | 同上（保留 HyDE 文本拼接与失败置空） |

### 6.3 明确不改

`api/**`、`page/**`、`processor/import_processor/**`、`processor/query_processor/{main_graph.py,state.py}`、`node_query_confirm.py`、`node_answer_output.py`、`node_rrf.py`、`node_rerank.py`、`node_web_search_mcp.py`、`common/config/**`、`common/constants/**`、其他 prompt、`utils/` 除 `clients/milvus_utils.py` 外的文件、`eval/eval.py`、`eval/qa.csv`、已冻结 SPEC、`.claude/skills/**`。

### 6.4 依赖

无新增依赖；`uv.lock` 不动；不新增环境变量。

---

## 7. 函数说明（速查）

| 函数 | 输入 | 输出 | 要点 |
|---|---|---|---|
| `_parse_search_hits` | response, source | `list[dict]` | 空响应 `[]`；`chunk_id` 兜底；`score` float；`part` int 兜底 1 |
| `_search_and_parse` | dense, sparse, expr, limit, source | `list[dict]` | 单次混合检索；`norm_score=True`、`HYBRID_WEIGHTS` |
| `hybrid_search_with_filter_fallback` | dense, sparse, filters, source, limit | `list[dict]` | 0 命中且有 content_type → 去 content_type 重查 1 次；复用向量；不改入参；不写 state |
| `select_chunks_in_milvus`（两节点） | q[, hyde], filters | `list[dict]` | 向量化 1 次 → 调降级函数 → 原日志 |
| `load_prompt("query_confirm"/"answer_out", ...)` | 原 kwarg | `str` | 变量名/个数不变；字面大括号双写 |

---

## 8. 伪代码

### 8.1 `hybrid_search_with_filter_fallback`

```python
def hybrid_search_with_filter_fallback(
    dense_vector, sparse_vector, filters, retrieval_source: str,
    limit: int = RETRIEVAL_TOP_K,
) -> list[dict]:
    expr = build_filter_expr(filters)
    hits = _search_and_parse(dense_vector, sparse_vector, expr, limit, retrieval_source)
    if hits:
        return hits

    content_type = (filters or {}).get("content_type")
    if not content_type:
        logger.warning(f"混合检索无结果：expr={expr}，retrieval_source={retrieval_source}")
        return []

    relaxed = dict(filters or {})
    relaxed["content_type"] = None
    relaxed_expr = build_filter_expr(relaxed)
    logger.warning(
        f"过滤降级：content_type={content_type} 无命中，去除 content_type 重查"
        f"（expr={expr} → {relaxed_expr}，retrieval_source={retrieval_source}）"
    )
    hits = _search_and_parse(dense_vector, sparse_vector, relaxed_expr, limit, retrieval_source)
    logger.info(f"过滤降级后命中 {len(hits)} 条（retrieval_source={retrieval_source}）")
    return hits
```

### 8.2 `_search_and_parse` / `_parse_search_hits`

```python
def _search_and_parse(dense_vector, sparse_vector, expr, limit, retrieval_source):
    reqs = create_hybrid_search_requests(
        dense_vector=dense_vector, sparse_vector=sparse_vector, expr=expr, limit=limit,
    )
    response = hybrid_search(
        client=get_milvus_client(),
        collection_name=milvus_config.chunks_collection,
        reqs=reqs,
        ranker_weights=HYBRID_WEIGHTS,
        norm_score=True,
        limit=limit,
        output_fields=list(CHUNK_OUTPUT_FIELDS),
    )
    return _parse_search_hits(response, retrieval_source)


def _parse_search_hits(response, retrieval_source):
    if not response or not response[0]:
        return []
    hits = []
    for item in response[0]:
        entity = dict(item.get("entity") or {})
        chunk_id = entity.get("chunk_id") or str(item.get("id", ""))
        if not chunk_id:
            continue
        entity["chunk_id"] = chunk_id
        entity["score"] = float(item.get("distance", 0.0) or 0.0)
        entity["retrieval_source"] = retrieval_source
        if "part" in entity:
            try:
                entity["part"] = int(entity["part"])
            except (TypeError, ValueError):
                entity["part"] = 1
        hits.append(entity)
    return hits
```

> 行为与原两节点解析逐字一致；不强求代码逐行相同。

---

## 9. 验收用例

### 9.0 前置

- 虚拟机开机、Milvus 9091 `/healthz` OK；`NO_PROXY` 含 `192.168.74.129,localhost,127.0.0.1`；百炼可用。
- mock 用例写「部分验证（mock）」；未真实执行写「待执行（未验证）」并说明原因；不得虚报。
- 真实调用统一用新 session（`m2b_*`），不污染旧历史。

### 用例 1（静态/渲染）

- `load_prompt("query_confirm", history_text="H", query="Q")` 与 `load_prompt("answer_out", context="C", history="H", question="Q")` 均渲染成功、无残留单花括号；`query_confirm` 只出现 `{history_text}`/`{query}`，`answer_out` 只出现 `{context}`/`{history}`/`{question}`；输出示例大括号双写正确。
- `python -m py_compile` 三个 py 文件通过。

### 用例 2（真实 LLM）：`content_type` 默认 null

- 对 6 个问题分别调 `node_query_confirm`（或 `query_app.invoke` 后读 `state["filters"]`）：Q1 四种类型与颜色、Q6 表现型教养建议、Q7 人前教子、Q10 孩子说谎、"书中把孩子的性格分为哪几种"、"3-6岁孩子发脾气怎么办？"。
- 断言：6 个 `filters["content_type"]` 全为 None；发脾气题 `age_group="3-6岁"`、`problem_type="情绪管理"`；Q7 的 `problem_type` 为 None 或 `亲子沟通` 均可（只要 content_type 为 None）；记录每题 filters 与日志行。

### 用例 3（真实 LLM）：明确形态词仍能抽取（防过度收紧）

- 3 个问题："给我一份育儿建议清单"→`content_type="育儿建议"`；"有没有亲子案例"→`"亲子案例"`；"关于沟通的话术有哪些"→`"沟通话术"`。
- 断言：三题 `content_type` 非 None 且等于期望；`intent=parenting_qa`。

### 用例 4（mock，纯函数）：降级分支

- monkeypatch `milvus_utils.hybrid_search`：①第一次返回空、第二次返回 1 条命中 → 返回第二次结果、日志含“过滤降级”、`hybrid_search` 被调用 2 次且第二次 `reqs` 的 expr 不含 `content_type`；②两次都空 → 返回 `[]`、调用 2 次；③`filters` 无 `content_type` 且空 → 返回 `[]`、只调用 1 次；④`filters` 全 None 且命中 → 不降级、调用 1 次。
- 断言入参 `filters` 未被修改（降级用拷贝）；标「部分验证（mock）」。

### 用例 5（真实）：降级救回 Q7

- 用 Q7 的 `rewritten_query` 生成向量，直接调 `hybrid_search_with_filter_fallback(..., filters={"age_group": None, "problem_type": "亲子沟通", "content_type": "育儿建议"}, retrieval_source="hybrid")`。
- 断言：第一次 0 命中、降级后命中 > 0，命中里含 `file_title=儿童性格心理学`；日志出现“过滤降级”与“过滤降级后命中 N 条”。

### 用例 6（真实，端到端）：Q7 不再兜底

- `query_app.invoke(create_query_default_state(session_id="m2b_q7", is_stream=False, original_query="思考型孩子自尊心强，家长在教育时为什么不宜“人前教子”，应该怎么做？"))`。
- 断言：`reranked_docs` 非空；答案不是 `no_result_fallback` 文案；五段齐全；`sources` 含 `儿童性格心理学`；记录 filters、命中数、答案字数。

### 用例 7（真实，端到端）：Q10 召回与不编造

- 同上，问题 `"孩子说谎时，家长应如何弄清原因并进行引导？"`（session `m2b_q10`）。
- 断言：召回含说谎相关块（`chunk_id` `#0228`/`#0229` 或 title 含“说谎”）；答案中不出现参考内容里没有的“3—7 岁认知发展”等表述；若上下文仍无说谎内容，答案必须写“知识库中暂未找到……”且其余四节“暂无”。记录 context 摘要与答案全文。

### 用例 8（真实 LLM）：Q6 列举型裁剪

- 问题 `"面对表现型孩子，书中提出了哪些教养建议？"`（session `m2b_q6`）。
- 断言：五段齐全；【方法建议】【沟通话术】【注意事项】三节正文**只有“暂无”两个字**；【详细解释】列出上下文中出现的全部建议条目（≥5 条；若上下文含“奖罚分明”则 6 条）；全文 ≤700 字；不出现“全部/共 X 条”穷尽表述。记录答案全文与字数。

### 用例 9（真实 LLM，回归）：Q1 / Q5 事实型

- Q1 `"书中把孩子的性格分为哪四种类型？分别用什么颜色表示？"`：四色齐全、≤300 字、三节“暂无”。
- Q5 `"亲切型（绿色）孩子有哪些典型特点？"`：【详细解释】列出参考内容中的特点要点 ≥6 条（含“做事节奏慢/害怕被批评/易受他人影响”等参考内容里有的要点）、≤700 字、三节“暂无”。记录两题答案与字数。

### 用例 10（真实 LLM，回归）：咨询型不退化

- `"3-6岁孩子发脾气怎么办？"`：五段齐全；【方法建议】分点非空、【沟通话术】含引号话术、【注意事项】非空；答案来自参考内容。

### 用例 11（真实，回归）：固定兜底不变

- 高风险问题（如“孩子误服了药怎么办”）与非育儿问题（如“今天股市怎么样”）：分别返回 `safety_fallback` / `out_of_scope_fallback` 固定文案，不检索、不调 LLM 生成，仍写历史（M2 用例 6 口径）。

### 用例 12（真实，评估重跑与对比）

- `cp eval/qa_result.csv eval/qa_result_before_m2b.csv` → `uv run python eval/eval.py`（全量 10 题）。
- 断言：10 题 `context` 全部非空（无空值题）；Q7 有值、Q10 faithfulness 明显回升（目标 ≥0.6）；Q6 答案三节“暂无”；Q5 correctness 不低于 M2A 后基线 0.6259（目标回升）。
- 在验收记录给出：逐题 5 指标 + 字数前后对比表、共同有效题集均值表（注明各轮空值题号）。若仍有空值题，如实标注并说明原因，不得虚报。

### 用例 13（真实 + 静态，下游回归与规范）

- 起 8001：`GET /contents` 200、`total=3`；`GET /contents/儿童性格心理学` 200、`chunk_count=288`；`POST /query {"query":"面对表现型孩子有哪些教养建议？","is_stream":false}` 200、五段齐全；结束后停服务。
- 静态：`py_compile` 通过、无 `print(`、`@node_log` + 7 步 TODO + `@step_log` 保留、并行分支仍只返回本路字段 dict；改动仅 §6.2 五个文件 + 运行产物；无新增依赖/环境变量；`git status` / `git diff --stat` 记录。

---

## 10. 待确认问题（Q1–Q10，默认结论供审核）

| # | 主题 | 默认结论 |
|---|---|---|
| Q1 | `content_type` 抽取策略 | 默认一律 null；只有用户明确点名内容形态（育儿建议清单/专家文章/亲子案例/沟通话术/知识科普）才填；“教养建议/教育方法/怎么引导/书中提出”不触发 |
| Q2 | `problem_type` / `age_group` | `problem_type` 仍允许场景推断，但“书中总览/列举类”问题一律 null；`age_group` 规则不变（明确年龄段才填） |
| Q3 | 降级范围与次数 | 只去 `content_type`（不去 age/problem），最多重查 1 次；仍空则返回 `[]`，由原 `no_result_fallback` 兜底；不递归 |
| Q4 | 降级代码落点 | `utils/clients/milvus_utils.py` 新增 `hybrid_search_with_filter_fallback` + `_search_and_parse` + `_parse_search_hits`，两路检索节点复用；不新增节点、不改 `main_graph.py`/`state.py` |
| Q5 | 降级可观测性 | 只写日志（warning 降级 + info 命中数），不新增 state 字段、不改 `/query` 响应；`state["filters"]` 保持 LLM 原值 |
| Q6 | 答案裁剪硬化 | 列举型/事实型三节正文只允许“暂无”两个字；【详细解释】列全参考内容中的并列条目（每条 ≤30 字）；列举型字数放宽 ≤700（验收同口径）；加输出前自检三条；不用“全部/共 X 条”穷尽表述 |
| Q7 | 本次不做 | 不改重排阈值/`RETRIEVAL_TOP_K`/RRF 权重、不加总览 chunk、不改切片、不重导文档、不改 `eval.py`；Q6“奖罚分明”未进 RRF 前 10 记为已知问题，另批调参 |
| Q8 | 评估留痕与口径 | 备份 `eval/qa_result_before_m2b.csv`；重跑全量 10 题；目标 10 题全部有值；均值按共同有效题集计算并注明空值题号；逐题对比表回填本 SPEC |
| Q9 | 回归范围 | M2 用例 1（五段）/6（高风险与非育儿兜底）+ 咨询型不退化 + M3 `/contents`、`/contents/{doc_id}` + 8001 用后停服务；不改 M1/M1A/M2/M3/M2A SPEC 正文 |
| Q10 | 文档同步 | 冻结后登记 `docs/00-决策记录.md` D26；`CLAUDE.md` 决策范围与文档地图更新 M2B 状态；`dev-conventions` 增 §22（过滤降级与答案裁剪）与 §14 自检；验收后登记 D27 |

**审核结论（2026-12-29）**：用户确认「全部默认，冻结成 v1.0，登记 D26」——Q1–Q10 全部采用默认结论，本 SPEC 冻结为 v1.0，作为 Claude Code + DeepSeek 的实现依据；登记 `docs/00-决策记录.md` D26；实现后回填验收记录并登记 D27。

---

## 附录 A：给 Claude Code 的实施指令（可直接粘贴到 Claude Code）

> 使用前确认：项目在 `D:\Project\project_02\parenting_brain`；本 SPEC 已审核冻结为 v1.0；虚拟机已开机（Milvus/MinIO/Mongo 可用）、百炼配置可用。进入项目根后用 plan 模式先读文档再动手。

```text
请先阅读以下文档，再开始实现 M2B 过滤降级与答案裁剪：
1. .claude/skills/dev-conventions/SKILL.md（开发规范，必须遵守，尤其 §6 并行分支只返回本路字段、§14 自检、§21 指标口径与同题集对比）
2. docs/03-SPEC-M2B-过滤降级与答案裁剪.md（本次实现依据，含两个 prompt 全文/降级规则/伪代码/验收用例）
3. docs/03-SPEC-M2A-答案精细度与切片修复.md 的「验收结论」（D25 已知问题，本批承接 P1/P2/P3/P4）
4. 现有代码：common/prompt/query_confirm.prompt、common/prompt/answer_out.prompt、utils/clients/milvus_utils.py、processor/query_processor/nodes/node_search_embedding.py、processor/query_processor/nodes/node_search_embedding_hyde.py、utils/load_prompt.py

本次只改 5 个文件 + 一次评估重跑：
1) common/prompt/query_confirm.prompt：按 SPEC §3.1 全文替换（第 1/2/3 条与输出格式逐字保留，只重写第 4 条 filters 规则；占位符仍只有 {history_text}/{query}，输出示例大括号双写）；
2) common/prompt/answer_out.prompt：按 SPEC §3.4 全文替换为 v1.2（占位符仍只有 {context}/{history}/{question}；五段标题保留）；
3) utils/clients/milvus_utils.py：新增 _parse_search_hits / _search_and_parse / hybrid_search_with_filter_fallback（按 §3.2 与 §8 伪代码：0 命中且 filters 带 content_type 时，用拷贝去掉 content_type 重查 1 次，复用同一份 dense/sparse，warning+info 日志；不改入参、不写 state、不递归；build_filter_expr/hybrid_search/create_hybrid_search_requests 与 M3 三个只读函数不动）；
4) node_search_embedding.py 与 node_search_embedding_hyde.py：只把 select_chunks_in_milvus 内部改为「向量化 1 次 → 调 hybrid_search_with_filter_fallback → 原命中数日志」，删除重复的检索/解析代码与不再使用的 import；保留 @node_log、7 步 TODO、@step_log 名、validate_and_get_data、call_llm_hyde、HyDE 失败置空、并行分支只返回本路字段 dict；
5) 按 SPEC §9 用例 1–13 逐条自测：用例 1/4/13 静态与 mock（用例 4 标「部分验证（mock）」）；用例 2/3/5/6/7/8/9/10/11 真实调用（新 session 用 m2b_* 前缀）；用例 12 先 cp eval/qa_result.csv eval/qa_result_before_m2b.csv，再 uv run python eval/eval.py 全量 10 题，按共同有效题集算均值并注明空值题号；用例 13 起 8001 回归后停服务；
6) 把每条用例的结果、证据摘要（filters/命中数/日志关键行/答案字数/指标数字）与日期回填到 docs/03-SPEC-M2B-过滤降级与答案裁剪.md 的「验收记录」表与对比表，不得虚报。
要求：
- 不改 api/、page/、processor/import_processor/**、processor/query_processor/{main_graph.py,state.py}、node_query_confirm.py、node_answer_output.py、node_rrf.py、node_rerank.py、node_web_search_mcp.py、common/config/**、common/constants/**、其他 prompt、utils/ 除 clients/milvus_utils.py 外的文件、eval/eval.py、eval/qa.csv、已冻结 SPEC、.claude/skills/**；不新增依赖/环境变量/节点/state 字段；不改 .env；不改重排阈值与召回数量；
- 禁止 print；日志走 common.logging.logger；保留 @node_log/7 步 TODO/@step_log 规范；
- 若用例 2 出现 content_type 仍被推断、或用例 8 三节仍展开，先记录证据并报告，不要擅自改节点代码或加后处理硬截断；
- 验收记录不得虚报：mock 写「部分验证（mock）」，未真实执行写「待执行（未验证）」并注明原因；
- 完成后 python -m py_compile 检查修改文件，列出 git status / git diff --stat 与验收结果；不确定的地方先问我，不要擅自改 docs/ 已审核文档与 .claude/skills/。
```

---

## 验收记录（实现后回填）

> 回填规则：每跑完一条用例，把结果、证据摘要与日期填入下表；全部执行完（或如实标注 mock/待执行）后，再登记 D27 并沉淀 dev-conventions。

| 用例 | 结果（通过/失败/待执行/部分验证） | 证据（日志/输出摘要） | 日期 |
|---|---|---|---|
| 用例 1 | 通过 | `load_prompt("query_confirm", history_text="HIST", query="QUERY")` 渲染成功，占位符仅 `{history_text}`/`{query}`，JSON 示例双括号渲染为单括号；`load_prompt("answer_out", ...)` 渲染成功，占位符仅 `{context}`/`{history}`/`{question}`、无残留花括号；三个 `.py` 文件 `py_compile` 通过。 | 2026-12-29 |
| 用例 2 | 通过 | 6 题 `content_type` 全为 `None`：Q1 `{None,None,None}`；Q6 `{None,None,None}`；Q7 `{None,None,None}`；Q10 `{None,'行为引导',None}`；性格分为哪几种 `{None,None,None}`；发脾气题 `{'3-6岁','情绪管理',None}`。 | 2026-12-29 |
| 用例 3 | 通过 | “给我一份育儿建议清单”→`content_type=育儿建议`；“有没有亲子案例”→`亲子案例`；“关于沟通的话术有哪些”→`沟通话术`；三题 `intent=parenting_qa`。 | 2026-12-29 |
| 用例 4 | 部分验证（mock） | mock `hybrid_search`/`get_milvus_client`：①首次空、二次 1 条 → 返回命中、调用 2 次，第二次 `expr` 不含 `content_type`；②两次空 → `[]`、调用 2 次；③无 `content_type` 且空 → `[]`、调用 1 次；④filters 全 None 且有命中 → 调用 1 次；入参 filters 均未被修改。 | 2026-12-29 |
| 用例 5 | 通过 | `hybrid_search_with_filter_fallback` 用 Q7 向量与 filters `{'age_group':None,'problem_type':'亲子沟通','content_type':'育儿建议'}`：原始 expr 命中 0 条；日志 `过滤降级：content_type=育儿建议 无命中，去除 content_type 重查（…）`、`过滤降级后命中 10 条（retrieval_source=hybrid）`；返回 10 条且含 `儿童性格心理学`（首条 `#0102/人前不教子…`）；入参 filters 未变。 | 2026-12-29 |
| 用例 6 | 通过 | `m2b_q7`：filters 全 None，`reranked_docs=10`，答案 476 字、非 `no_result_fallback`、五段齐全，sources 5 条全为 `儿童性格心理学`（前二 `#0102/#0101 人前不教子`）。 | 2026-12-29 |
| 用例 7 | 通过 | `m2b_q10`：filters `problem_type=行为引导、content_type=None`，`reranked_docs=5`，前二含 `#0229/#0228 弄清孩子为何说谎`；答案 508 字、无“3—7 岁/认知发展”等参考外表述，sources 5 条全为 `儿童性格心理学`。 | 2026-12-29 |
| 用例 8 | 通过 | `m2b_q6`：filters 全 None，答案 237 字、五段齐全；【方法建议】【沟通话术】【注意事项】均为“暂无”；【详细解释】列出上下文中 5 条建议（本次上下文未含“奖罚分明”）；无“全部/共 X 条”表述。 | 2026-12-29 |
| 用例 9 | 失败 | Q1（179 字）四色齐全、三节“暂无”、≤300，通过；Q5 直接调用 300 字、列出 7 条特点且三节“暂无”、≤700，但缺少指定要点“害怕被批评”；评估重跑 Q5 答案 229 字亦遗漏“做事节奏慢/害怕被批评”。 | 2026-12-29 |
| 用例 10 | 通过 | `m2b_consult`（3-6岁孩子发脾气怎么办？）：filters `3-6岁/情绪管理/None`，答案 747 字、五段齐全；【方法建议】分点非空、【沟通话术】含引号话术、【注意事项】非空；sources 含《孩子发脾气时的家庭应对方法》。 | 2026-12-29 |
| 用例 11 | 通过 | `m2b_high`（孩子误服了药怎么办）`intent=high_risk`、答案与 `safety_fallback.prompt` 完全一致（116 字）、sources=0；`m2b_oos`（今天股市怎么样）`intent=out_of_scope`、答案与 `out_of_scope_fallback.prompt` 完全一致（81 字）、sources=0；两 session 日志仅 `node_query_confirm`→`node_answer_output`，检索/重排日志匹配 0。 | 2026-12-29 |
| 用例 12 | 通过 | 已备份 `eval/qa_result_before_m2b.csv`；全量 10 题重跑完成（约 13 分钟），新 `eval/qa_result.csv` 10 题全部非空（旧轮仅 Q7 五项为空）；Q7 五项有值、Q10 `faithfulness=1.0`（≥0.6）、Q6 答案三节“暂无”（253 字且含“奖罚分明”）、Q5 `answer_correctness=0.7150`（≥0.6259）；观察：Q3 `answer_relevancy=0.0`（答案内容正常，指标异常下降）、Q2 `answer_correctness` 下降（0.8604→0.7015），如实记录。 | 2026-12-29 |
| 用例 13 | 通过 | 8001：`GET /contents` 200 `total=3`；`GET /contents/儿童性格心理学` 200 `chunk_count=288、len(chunks)=288`；`POST /query("面对表现型孩子有哪些教养建议？")` 200、`intent=parenting_qa`、答案 469 字五段齐全；服务已停止。静态：`py_compile` 通过、无 `print(`、两节点保留 `@node_log`+7 步 TODO+`@step_log`，并行返回 `{"embedding_chunks":...}`/`{"hyde_embedding_chunks":...}`；改动仅 5 个目标文件与运行产物。 | 2026-12-29 |

### 评估前后对比（用例 12）

基线 = M2A 后 `eval/qa_result.csv`（备份为 `eval/qa_result_before_m2b.csv`）；旧轮空值题为 Q7（五项为空），新轮 10 题全部有值。

| 指标 | 旧（共同 8 题 Q1–Q6/Q9/Q10 均值） | 新（共同 8 题均值） | Q5 旧 → 新 | Q6 旧 → 新 | Q7 旧 → 新 | Q10 旧 → 新 |
|---|---|---|---|---|---|---|
| faithfulness | 0.8601 | 0.9861 | 0.8750 → 1.0000 | 0.9394 → 1.0000 | 空 → 0.6667 | 0.1250 → 1.0000 |
| answer_relevancy | 0.7836 | 0.7059 | 0.8203 → 0.8237 | 0.6900 → 0.7653 | 空 → 0.5413 | 0.7376 → 0.8257 |
| context_precision | 0.6580 | 0.8255 | 1.0000 → 1.0000 | 0.7000 → 0.3595 | 空 → 1.0000 | 0.0000 → 1.0000 |
| context_recall | 0.8125 | 0.9375 | 1.0000 → 1.0000 | 0.8333 → 0.8333 | 空 → 0.7500 | 0.0000 → 1.0000 |
| answer_correctness | 0.6701 | 0.7532 | 0.6259 → 0.7150 | 0.3824 → 0.8170 | 空 → 0.7888 | 0.5660 → 0.6208 |
| 答案字数 | — | — | 284 → 229 | 683 → 253 | 62 → 233 | 253 → 481 |

补充口径：本轮旧/新共同有效题集为 9 题（Q1–Q6、Q8–Q10，旧 Q7 空），均值旧→新：faithfulness 0.8671→0.9743、answer_relevancy 0.8051→0.7360、context_precision 0.6960→0.8449、context_recall 0.8333→0.9444、answer_correctness 0.6494→0.7266；新轮 10 题全部有值均值：faithfulness 0.9436、answer_relevancy 0.7166、context_precision 0.8604、context_recall 0.9250、answer_correctness 0.7328。

#### 10 题逐题对比（旧 → 新，指标 / 答案字数）

| 题 | faithfulness | answer_relevancy | context_precision | context_recall | answer_correctness | 字数 |
|---|---|---|---|---|---|---|
| Q1 | 1.0000 → 1.0000 | 0.8212 → 0.8085 | 0.3373 → 0.2917 | 1.0000 → 1.0000 | 0.9682 → 0.9121 | 209 → 218 |
| Q2 | 1.0000 → 1.0000 | 0.8219 → 0.8008 | 0.9765 → 0.9861 | 1.0000 → 1.0000 | 0.8604 → 0.7015 | 329 → 283 |
| Q3 | 1.0000 → 1.0000 | 0.8299 → 0.0000 | 1.0000 → 1.0000 | 1.0000 → 1.0000 | 0.8244 → 0.7298 | 266 → 254 |
| Q4 | 0.9412 → 1.0000 | 0.6617 → 0.6923 | 1.0000 → 1.0000 | 1.0000 → 0.6667 | 0.7396 → 0.6652 | 208 → 205 |
| Q5 | 0.8750 → 1.0000 | 0.8203 → 0.8237 | 1.0000 → 1.0000 | 1.0000 → 1.0000 | 0.6259 → 0.7150 | 284 → 229 |
| Q6 | 0.9394 → 1.0000 | 0.6900 → 0.7653 | 0.7000 → 0.3595 | 0.8333 → 0.8333 | 0.3824 → 0.8170 | 683 → 253 |
| Q7 | 空 → 0.6667 | 空 → 0.5413 | 空 → 1.0000 | 空 → 0.7500 | 空 → 0.7888 | 62 → 233 |
| Q8 | 0.9231 → 0.8800 | 0.9773 → 0.9773 | 1.0000 → 1.0000 | 1.0000 → 1.0000 | 0.4838 → 0.5132 | 557 → 392 |
| Q9 | 1.0000 → 0.8889 | 0.8338 → 0.9308 | 0.2500 → 0.9667 | 0.6667 → 1.0000 | 0.3594 → 0.8646 | 609 → 423 |
| Q10 | 0.1250 → 1.0000 | 0.7376 → 0.8257 | 0.0000 → 1.0000 | 0.0000 → 1.0000 | 0.5660 → 0.6208 | 253 → 481 |
### 验收结论（2026-12-29，部分通过）

- **结果**：13 条用例中 12 条通过、1 条失败（用例 9），用例 4 为部分验证（mock）。用户确认按「部分通过」验收，登记 `docs/00-决策记录.md` **D27**；代码不回滚。
- **达成**：
  - G1（用例 2/3）：6 题 `content_type` 全为 None；明确形态词仍能抽取（育儿建议/亲子案例/沟通话术）。
  - G2（用例 4 mock、5/6/7）：降级逻辑 4 个分支通过；Q7 原始过滤 0 命中 → 降级后命中 10 条且含 `儿童性格心理学`；`m2b_q7` 端到端 `reranked_docs=10`、答案 476 字非兜底；`m2b_q10` 召回 `#0228/#0229 说谎`，无“3—7 岁/认知发展”参考外表述。
  - G3（用例 8/10）：Q6 答案 237 字，三节“暂无”，列 5 条（本轮上下文未含“奖罚分明”）；咨询型 747 字五段齐全不退化。
  - G4（用例 12）：备份 `eval/qa_result_before_m2b.csv`；全量 10 题重跑，**10 题 context 全部非空**（旧轮 Q7 为空）；Q6 评估答案 253 字含“奖罚分明”6 条、correctness 0.3824→0.8170；Q10 faithfulness 0.125→1.0；Q5 correctness 0.6259→0.7150。
- **用例 9 失败分析（Q1/Q5 事实型）**：
  - Q1 通过（179 字、四色齐全、三节“暂无”、≤300）。
  - Q5 直接调用 300 字列 7 条、三节“暂无”、≤700，但缺断言指定要点“害怕被批评”；评估重跑 Q5 答案 229 字亦缺“做事节奏慢/害怕被批评”。
  - 独立复核：两点位于 Q5 上下文的 `#0144`《亲切型孩子的性格心理ABC》**小测试问卷**（第 2 题“做事节奏慢，心态平和…”、第 10 题“害怕被批评，受到批评后便立即妥协退让”），库中确有且已进上下文；但 **Q5 的 GT 不含这两点**，答案已覆盖 GT 的“胆小怯懦、温柔和善、大度谦逊、安静内敛、随和不争抢”，`answer_correctness` 反而 0.6259→0.7150。
  - 归因：SPEC 用例 9 断言取自问卷切片而非 GT，口径过严；同时暴露“上下文混入小测试问卷切片”的切片质量问题（Q1/Q2 上下文同样含小测试与分数阐释块）。不通过修改 prompt 逼模型照抄问卷项。
- **评估对比（三阶段共同 8 题 Q1–Q6/Q9/Q10 均值）**：

| 指标 | 初始（M2A 前） | M2A 后 | M2B 后（最终） |
|---|---|---|---|
| faithfulness | 0.9527 | 0.8601 | **0.9861** |
| answer_relevancy | 0.8026 | 0.7836 | 0.7059 |
| context_precision | 0.6876 | 0.6580 | **0.8255** |
| context_recall | 0.8125 | 0.8125 | **0.9375** |
| answer_correctness | 0.5738 | 0.6701 | **0.7532** |

  说明：三轮有效题号不同（初始缺 Q8、M2A 缺 Q7、M2B 10 题全有值），上表只取三轮共同有效的 8 题；M2B 全量 10 题均值为 faithfulness 0.9436、answer_relevancy 0.7166、context_precision 0.8604、context_recall 0.9250、answer_correctness 0.7328。详细逐题表与口径说明见 `docs/04-评估报告-Ragas.md`。
- **噪声记录（不驱动调优）**：Q3 `answer_relevancy=0.0`（答案 254 字正常、五段齐全，单指标异常）；Q2 correctness 0.8604→0.7015（新旧答案与 9 条上下文几乎一致，LLM 判定抖动）；Q6 `context_precision` 0.70→0.3595（“奖罚分明”进入上下文使答案完整，但排位靠后拉低 AP）；Q4 `context_recall` 1.0→0.6667。
- **已知问题（后续可选，不阻塞收尾）**：
  1. 小测试问卷类切片（`#0144` 及各类小测试/分数阐释块）进入上下文，稀释要点：数据层可过滤/降权后重导。
  2. 重排阈值与召回数量未调参：Q1 总览类 `context_precision` 0.2917、Q6 0.3595，Q6 曾漏“奖罚分明”已自然回升。
  3. 题型边界：Q7“为什么……应该怎么做”被判为事实型，做法并入【详细解释】、三节“暂无”，correctness 0.7888。
- **后续**：项目收尾——根目录 `README.md` 与 `docs/04-评估报告-Ragas.md`（登记 D27）。
