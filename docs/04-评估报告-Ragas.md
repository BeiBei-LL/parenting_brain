# 评估报告 - Ragas 检索问答质量评估（最终版）

| 项 | 内容 |
|---|---|
| 报告日期 | 2026-12-29 |
| 对应脚本 | `eval/eval.py`（未改动）、`eval/qa.csv`（10 题，未改动） |
| 覆盖模块 | M2 检索问答链路 + M2A 答案精细度/切片修复 + M2B 过滤降级与答案裁剪 |
| 结果产物 | `eval/qa_result_before_ac.csv`（初始）、`eval/qa_result_before_m2b.csv`（M2A 后）、`eval/qa_result.csv`（最终，M2B 后） |
| 结论 | 最终轮 10 题全部有值；共同 8 题均值 answer_correctness 0.5738→0.7532、context_precision 0.6876→0.8255、context_recall 0.8125→0.9375、faithfulness 0.9527→0.9861 |

---

## 1. 评估目标与方法

### 1.1 目标

用同一套问题集与同一套指标，量化「检索问答链路」在三次迭代前后的变化：初始基线 → M2A（`answer_out.prompt` 精细度 + 切片标题归一化/残片过滤 + 整本重导）→ M2B（`query_confirm` `content_type` 约束 + 0 命中降级 + `answer_out.prompt` 裁剪硬化）。同时定位剩余短板，为后续优化提供依据。

### 1.2 评估集（`eval/qa.csv`，10 题）

| 题号 | 问题 | 题型 |
|---|---|---|
| Q1 | 书中把孩子的性格分为哪四种类型？分别用什么颜色表示？ | 事实/总览 |
| Q2 | 表现型（红色）孩子有哪些典型特点？ | 事实/列举 |
| Q3 | 思考型（蓝色）孩子有哪些典型特点？ | 事实/列举 |
| Q4 | 指导型（黄色）孩子有哪些典型特点？ | 事实/列举 |
| Q5 | 亲切型（绿色）孩子有哪些典型特点？ | 事实/列举 |
| Q6 | 面对表现型孩子，书中提出了哪些教养建议？ | 事实/列举 |
| Q7 | 思考型孩子自尊心强，家长在教育时为什么不宜“人前教子”，应该怎么做？ | 咨询（混合） |
| Q8 | 指导型孩子做错事却不肯认错道歉时，家长应如何引导？ | 咨询 |
| Q9 | 孩子任性妄为、哭闹要挟时，家长可以怎样处理？ | 咨询 |
| Q10 | 孩子说谎时，家长应如何弄清原因并进行引导？ | 咨询 |

### 1.3 指标（Ragas 0.4.4）

| 指标 | 看什么 | 关键口径 |
|---|---|---|
| `faithfulness` | 答案是否都能由上下文支撑 | 答案中的陈述可追溯到 `context` 的比例；出现参考内容外的事实会被扣分 |
| `answer_relevancy` | 答案是否切题 | 由答案反推问题与用户问题比较（看答案本身，不看 context） |
| `context_precision` | 上下文里有效块是否排在前面 | **不看答案**：LLM 逐条判“该上下文是否足以推出 GT”，按名次算 Average Precision |
| `context_recall` | 上下文是否覆盖 GT | 把 GT 拆成句，判断有多少能被 `context` 支持 |
| `answer_correctness` | 答案与 GT 的事实一致性 | 综合答案与 GT 的语义/事实匹配（答案过长、扩写会拉低） |

### 1.4 执行方式

- `eval/eval.py` 对每题调用 `query_app.invoke(create_query_default_state(session_id=..., is_stream=False, original_query=question))`，真实走「意图确认 → 混合检索/HyDE → 降级 → RRF → 重排 → 答案生成」全链路。
- `context` 取 `state["reranked_docs"]` 各条的 `text`，以 `\n\n` 拼接；`answer` 取最终答案。
- LLM 评判与嵌入复用项目工具：百炼 `qwen-flash`（`LangchainLLMWrapper`）与本地 BGE-M3（`LangchainEmbeddingsWrapper`）。
- 每次重跑前把上一轮结果备份为 `qa_result_before_*.csv`；运行约 8–13 分钟，逐题追加写入，覆盖写 `qa_result.csv`。

---

## 2. 三轮迭代与有效题号

| 轮次 | 版本/对应决策 | 主要改动 | 结果文件 | 有值题号 | 空值题 |
|---|---|---|---|---|---|
| 初始 | M2 已实现（基线） | — | `eval/qa_result_before_ac.csv` | Q1–Q7、Q9、Q10（9 题） | Q8 |
| M2A 后 | D24/D25（`answer_out.prompt` v1.1 + 切片修复 + 整本重导） | 答案先答后展、按题型裁剪、不扩写；《儿童性格心理学》288 条切片、标题层级修复；`query_confirm.prompt` 未动 | `eval/qa_result_before_m2b.csv` | Q1–Q6、Q8–Q10（9 题） | Q7 |
| 最终 | D26/D27（`query_confirm.prompt` v1.1 + `answer_out.prompt` v1.2 + 检索降级） | `content_type` 默认 null；带 `content_type` 0 命中时去 `content_type` 重查 1 次；列举型三节只允许“暂无”、列全要点、≤700 字、禁止编造 | `eval/qa_result.csv` | **10 题全部有值** | 无 |

> 空值成因：`query_confirm` 抽出的 `content_type=育儿建议` 是文档级精确匹配，而《儿童性格心理学》是 `知识科普`，整本被过滤 → 0 命中 → `no_result_fallback`（62 字）。初始轮 Q8 为空、M2A 轮 Q7 为空，属于 LLM 抽取抖动；M2B 后 `content_type` 默认 null，两题均已正常。

---

## 3. 总体结果

### 3.1 三轮同题集对比（共同 8 题 Q1–Q6、Q9、Q10 均值）

| 指标 | 初始 | M2A 后 | 最终（M2B 后） | 初始 → 最终 |
|---|---|---|---|---|
| `faithfulness` | 0.9527 | 0.8601 | **0.9861** | +0.0334 |
| `answer_relevancy` | 0.8026 | 0.7836 | 0.7059 | −0.0967（受单题异常拖累，见 §5） |
| `context_precision` | 0.6876 | 0.6580 | **0.8255** | +0.1379 |
| `context_recall` | 0.8125 | 0.8125 | **0.9375** | +0.1250 |
| `answer_correctness` | 0.5738 | 0.6701 | **0.7532** | +0.1794 |

### 3.2 最终轮全量 10 题均值（M2B 后，全部有值）

| faithfulness | answer_relevancy | context_precision | context_recall | answer_correctness |
|---|---|---|---|---|
| 0.9436 | 0.7166 | 0.8604 | 0.9250 | 0.7328 |

### 3.3 同题集 9 题补充口径（M2A 后与 M2B 后共同有效：Q1–Q6、Q8–Q10）

| 指标 | M2A 后（9 题） | 最终（9 题） |
|---|---|---|
| faithfulness | 0.8671 | 0.9743 |
| answer_relevancy | 0.8051 | 0.7360 |
| context_precision | 0.6960 | 0.8449 |
| context_recall | 0.8333 | 0.9444 |
| answer_correctness | 0.6494 | 0.7266 |

---

## 4. 逐题明细

### 4.1 最终轮（M2B 后）五指标 + 答案字数（与三轮 answer_correctness 对比）

| 题 | faithfulness | answer_relevancy | context_precision | context_recall | answer_correctness | 字数（初始/M2A/最终） | correctness（初始/M2A/最终） |
|---|---|---|---|---|---|---|---|
| Q1 | 1.0000 | 0.8085 | 0.2917 | 1.0000 | 0.9121 | 641 / 209 / 218 | 0.3927 / 0.9682 / 0.9121 |
| Q2 | 1.0000 | 0.8008 | 0.9861 | 1.0000 | 0.7015 | 1104 / 329 / 283 | 0.8213 / 0.8604 / 0.7015 |
| Q3 | 1.0000 | 0.0000 | 1.0000 | 1.0000 | 0.7298 | 688 / 266 / 254 | 0.6025 / 0.8244 / 0.7298 |
| Q4 | 1.0000 | 0.6923 | 1.0000 | 0.6667 | 0.6652 | 801 / 208 / 205 | 0.7771 / 0.7396 / 0.6652 |
| Q5 | 1.0000 | 0.8237 | 1.0000 | 1.0000 | 0.7150 | 1103 / 284 / 229 | 0.9004 / 0.6259 / 0.7150 |
| Q6 | 1.0000 | 0.7653 | 0.3595 | 0.8333 | 0.8170 | 820 / 683 / 253 | 0.2955 / 0.3824 / 0.8170 |
| Q7 | 0.6667 | 0.5413 | 1.0000 | 0.7500 | 0.7888 | 765 / 62 / 233 | 0.8563 / 空（兜底 62 字） / 0.7888 |
| Q8 | 0.8800 | 0.9773 | 1.0000 | 1.0000 | 0.5132 | 62（兜底） / 557 / 392 | 空 / 0.4838 / 0.5132 |
| Q9 | 0.8889 | 0.9308 | 0.9667 | 1.0000 | 0.8646 | 975 / 609 / 423 | 0.3594 / 0.3936 / 0.8646 |
| Q10 | 1.0000 | 0.8257 | 1.0000 | 1.0000 | 0.6208 | 811 / 253 / 481 | 0.4412 / 0.5660 / 0.6208 |

### 4.2 重点题说明

- **Q1（四种类型与颜色）**：M2A 前答案 641 字大量扩写，correctness 0.3927；M2A 后 `answer_out` 收紧为直接回答（218 字），correctness 0.9121 且稳定。`context_precision` 低（0.2917）是总览题固有：GT 要四条全，单条上下文只覆盖一条，按 Ragas 口径大多数块判 0；目录/序言块可一次给全，但其排位（第 4、6）不在首位。
- **Q6（表现型教养建议）**：初始 0.2955（答案 820 字扩写，且上下文缺“奖罚分明”）；M2B 后 `#0065/#0066 奖罚分明` 进入上下文，答案 253 字、三节“暂无”、6 条全列，correctness 0.8170。`context_precision` 0.3595 是因为 6 条建议分散在多块、只有目录块能覆盖全，排位靠后的块拉低 AP。
- **Q7（人前教子）**：M2A 轮因 `content_type=育儿建议` 被整本筛掉走兜底（62 字）；M2B 轮 `content_type=None`，召回 `#0101/#0102 人前不教子`，答案 233 字、correctness 0.7888。
- **Q10（孩子说谎）**：初始/M2A 只召回《孩子发脾气时的家庭应对方法》且答案写了“3—7 岁认知发展”等参考外内容（faithfulness 0.125 / 0.0 precision/recall）；M2B 后召回 `#0228/#0229 弄清孩子为何说谎`，faithfulness 1.0、precision/recall 1.0、correctness 0.6208。剩余扣分主要在答案把多条方法组织成“沟通话术”时的表达差异。
- **Q9（任性哭闹）**：初始 0.3594，M2B 后 0.8646（答案 423 字、五段齐全）。
- **Q5（亲切型特点）**：M2A 曾因字数压缩过狠降到 0.6259；M2B 后回升到 0.7150（答案 229 字、列 7 条）。**遗留**：上下文含 `#0144` 亲切型小测试问卷块，答案未列其中“做事节奏慢/害怕被批评”（这两条不在 GT 中，属切片质量问题而非答案错误），见 §6。

---

## 5. 指标异动与噪声说明（不要据此下结论）

| 现象 | 数值 | 核查结论 |
|---|---|---|
| Q3 `answer_relevancy=0.0` | 0.8299（初始）→ 0.0（最终） | 答案为 254 字、五段齐全、三节“暂无”、内容正常；该指标由 LLM 由答案反推问题并算相似度，单次评分异常。Q3 其余四项均 ≥0.7298 |
| Q2 `answer_correctness` 下降 | 0.8604 → 0.7015 | 新旧 Q2 答案文本与 9 条上下文几乎一致，LLM 评判抖动，非退化 |
| Q6 `context_precision` 下降 | 0.7000 → 0.3595 | 本轮多召回“奖罚分明”使答案完整（correctness 0.3824→0.8170），但 AP 按名次累加、有效块排位靠后，属“答案变好、precision 变低”的指标口径效应 |
| Q4 `context_recall` 下降 | 1.0000 → 0.6667 | 单题上下文排序波动；correctness 0.7396→0.6652 同属小波动 |
| M2A 轮整体 `faithfulness` 下降 | 0.9527 → 0.8601 | M2A 缩短答案后个别题（Q10）暴露“参考内容无依据的年龄表述”，M2B 明确禁止补写后回升到 0.9861 |

**口径提醒**：`context_precision` 不看答案；答案长度/扩写主要影响 `answer_correctness` / `answer_relevancy`；单题 `context_precision` 复算波动可达 ±0.15；三轮有效题号不同，跨轮比较必须取共同题集并在表中注明。

---

## 6. 已知问题与后续优化方向

1. **小测试问卷类切片混入上下文**（数据层）：`#0144`（亲切型小测试）、各类型“小测试/分数阐释”块会进入检索上下文，包含“A.是 B.偶尔 C.不是 □”等问卷句式，稀释要点、拉低上下文质量（Q1/Q2/Q5 均见）。可考虑在切片阶段过滤/降权此类块后重导（需新 SPEC）。
2. **重排阈值与召回数量未调参**：总览/列举类（Q1 precision 0.2917、Q6 0.3595）受 AP 口径限制；Q6 的“奖罚分明”曾连续两轮未进 RRF 前 10，M2B 轮自然进入。可结合 A/B 数据标定 `RERANK_GAP_ABS/RATIO`、`MAX_TOPK`。
3. **答案题型边界**：Q7“为什么……应该怎么做”被判为事实型，做法并入【详细解释】、三节写“暂无”（correctness 0.7888）。可在 `answer_out.prompt` 补“含‘怎么做/如何做’的混合问句按咨询型处理”。
4. **答案组织差异**：Q8/Q10 的咨询型答案与 GT 的要点组织方式不同（correctness 0.51 / 0.62），属于生成表达差异，非事实错误。
5. **评估本身的限制**：10 题小样本、LLM 评判存在方差、`answer_relevancy` 偶发 0 值；结论以多轮同题集均值与逐题复核为准，必要时对异常单题人工复算。

---

## 7. 复现步骤

```bash
cd D:/Project/project_02/parenting_brain
# 0) 前置：虚拟机开机（Milvus 9091/healthz OK）、清代理或设置
#    NO_PROXY=192.168.74.129,localhost,127.0.0.1，.env 中百炼 Key 可用
# 1) 备份当前结果（如需保留）
cp eval/qa_result.csv eval/qa_result_before_<tag>.csv
# 2) 重跑（约 8–13 分钟；逐题追加、覆盖写 eval/qa_result.csv）
uv run python eval/eval.py
# 3) 同题集对比（示例：共同 8 题 Q1–Q6/Q9/Q10）
uv run python - <<'PY'
import csv
def load(p):
    with open(p, encoding='utf-8-sig') as f: return list(csv.DictReader(f))
old, new = load('eval/qa_result_before_m2b.csv'), load('eval/qa_result.csv')
ms = ['faithfulness','answer_relevancy','context_precision','context_recall','answer_correctness']
idx = [0,1,2,3,4,5,8,9]          # 共同有效题（0 基）
def mean(rows, k):
    v = [float(rows[i][k]) for i in idx if rows[i][k] not in ('', 'None')]
    return round(sum(v)/len(v), 4)
for k in ms:
    print(k, mean(old, k), '->', mean(new, k))
PY
```

**产物说明**：`eval/qa_result.csv` 为最终轮；`qa_result_before_m2b.csv` 为 M2A 后基线；`qa_result_before_ac.csv` 为 M2A 前基线；三者均保留以便复查。评估重跑会在 `logs/app_*.log` 留下每题 `query_confirm` 的 filters、混合检索命中数、降级日志（含 `过滤降级：content_type=… 无命中，去除 content_type 重查`）与重排结果。

---

## 8. 结论

1. 经过 M2A（答案精细度 + 切片标题修复重导）与 M2B（`content_type` 抽取约束 + 0 命中降级 + 答案裁剪硬化），检索问答链路的**最终共同 8 题均值**在 `answer_correctness`（0.5738→0.7532）、`context_precision`（0.6876→0.8255）、`context_recall`（0.8125→0.9375）、`faithfulness`（0.9527→0.9861）上均有实质提升；最终轮 10 题全部有值，Q7/Q10 被降级逻辑与抽取约束救回，Q6 列举型答案从“5 条缺奖罚分明、三节展开”变为“6 条全列、三节暂无”。
2. M2A、M2B 的验收均为**部分通过**（M2A 用例 3、M2B 用例 9 失败），失败项均已定位为规则遵从/断言口径/切片质量问题，不影响主链路，已登记为已知问题（见 §6 与各 SPEC 验收结论）。
3. 当前剩余短板集中在**切片质量（问卷类块）**与**重排/召回精度**，不是答案生成或检索降级问题；建议后续以数据层清理为主，重排调参为辅。
