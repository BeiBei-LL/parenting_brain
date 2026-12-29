# SPEC - M1A 大 PDF 切分导入（v1.0 已审核冻结）

| 项 | 内容 |
|---|---|
| 模块编号 | M1A（M1 内容导入链路的增量模块） |
| 模块名称 | 大 PDF 切分导入（MinerU 超页数上限的切分 → 逐片解析 → 合并） |
| 文档版本 | v1.0（已审核冻结，2026-12-29） |
| 日期 | 2026-12-29 |
| 状态 | 已审核冻结（Q1–Q10 全部确认 + 2 项补充确认）→ 作为 Claude Code + DeepSeek 的实现依据；实现后回填验收结果 |
| 依赖 | M0 公共层、M1 已实现（`processor/import_processor/nodes/node_pdf_to_md.py`、`common/config/mineru_config.py`）、MinerU 在线 API（单文件 ≤ 200 页）、`pypdf`（仅本地读页数/书签/拆页，不调外部接口） |
| 参考旧项目 | 无（旧项目 `shopkeeper_brain` 的 `node_pdf_to_md` 无切分逻辑；本模块为新增，仅复用新项目 M1 已有实现结构） |
| 下一步 | 已审核冻结：`docs/00-决策记录.md` 已登记 D22；按附录 A 交 Claude Code + DeepSeek 实现 |

> 背景：M1 用例 2 补跑时发现 MinerU 在线 API 对单文件有 **200 页硬上限**（`number of pages exceeds limit (200 pages)`），`doc/儿童性格心理学.pdf` 共 300 页被直接拒绝，当时只能用 6 页节选补跑。本模块在 `node_pdf_to_md` 内部完成「先按上限切分 → 逐片交给 MinerU → 解析后合并回一份 Markdown + 图片目录」，使下游 `node_md_img` / `node_document_split` / `node_metadata_extract` / `node_bge_embedding` / `node_import_milvus` **一行都不用改**，最终数据对象与「整本一次解析」完全一致（1 篇文档、1 套连续 `chunk_id`、1 份元数据）。

---

## 1. 模块目标与边界

### 1.1 做什么（MVP 必须）

| # | 目标 | 验收口径（见 §9） |
|---|---|---|
| G1 | PDF 总页数超过单片上限时，生成不破坏章节的切分计划：优先按 **PDF 顶层书签起始页** 找切点，无可用书签则按上限硬切 | §3.2 / §3.3；用例 1、2 |
| G2 | 按切分计划把 PDF 拆成多个 ≤ 上限页的分片文件，逐片调用 MinerU（复用现有上传/轮询/下载/解压流程），单片异常重试 1 次 | §3.4 / §3.5；用例 4、5、6 |
| G3 | 把各片解析结果（Markdown + 图片）合并回 `{stem}/{stem}.md` 与 `{stem}/images/`，下游节点、入库数据、`chunk_id` 连续性与单次解析一致 | §3.6；用例 3、5、6 |
| G4 | 限制可配：`MINERU_MAX_PAGES_PER_PART`（默认 200，代码钳制 ≤ 200）、`PDF_MAX_TOTAL_PAGES`（默认 2000，超限直接失败） | §3.1；用例 2、8 |
| G5 | 页数 ≤ 单片上限时完全走 M1 原有单次解析路径，行为与日志（新增一行「无需切分」）之外无变化 | §3.7；用例 7 |

### 1.2 不做什么（划清边界）

- **不改 MinerU 调用协议**：`POST /file-urls/batch` → PUT 上传 → `GET /extract-results/batch/{batch_id}` 轮询 → 下载 zip，字段与现有实现一致（仅把「轮询超时」做到可按分片放宽，见 §3.5 说明）。
- **不改下游节点**：`node_md_img`、`node_document_split`、`node_metadata_extract`、`node_bge_embedding`、`node_import_milvus` 一行不改；不改 `node_entry`、`main_graph.py`、`state.py`。
- **不改接口与页面**：`api/file_import_service.py`（8000）、`page/import.html`、M2 的 8001 服务与页面均不改；任务状态机、`done_tasks`/`running_tasks` 中文名（`PDF转Markdown`）不变。
- **不动已入库数据与外部存储结构**：不改 Milvus 集合/字段、Mongo 集合、MinIO 对象键；不做「已入库旧文档重切分/重跑」脚本。
- **不做并行分片解析 / 断点续传 / 任务队列**：分片串行解析，失败即整个任务 `failed`；重跑由用户重新上传触发。
- **不做跨片语义拼接**：不合并跨页段落、不改 Markdown 内容，只在「同名图片不同内容」冲突时重命名图片并改写该片 Markdown 引用。
- **不做加密 / 损坏 / 扫描件特殊处理**：沿用 MinerU 报错并向上抛。
- **不新增 Q 以外配置**：除 §5.3 两个环境变量外，不改其他配置键、不改 `.env`（缺省值生效）。

### 1.3 上下游依赖图

```text
api/file_import_service.py (8000，不变)
   └─ processor/import_processor/main_graph.py (不变) → node_entry (不变) → node_pdf_to_md（本次改造）
                                                                       │
        ┌──────────────────────────────────────────────────────────────┼───────────────────────────────┐
        ▼                                                              ▼                               ▼
common/config/mineru_config.py                          utils/pdf_split_utils.py（新增）          MinerU 在线 API
  + max_pages_per_part (默认 200)                         ├─ normalize_split_limits               （每片一次：上传→轮询→下载 zip）
  + max_total_pages   (默认 2000)                          ├─ read_pdf_page_count
                                                           ├─ read_pdf_outline_pages
                                                           ├─ plan_pdf_parts（纯函数）
                                                           ├─ split_pdf_parts（pypdf 拆页）
                                                           ├─ locate_markdown_file
                                                           └─ merge_part_outputs（md + images 合并）
        │
        ▼
输出目录 {local_dir}/{stem}/：
  {stem}.md              ← 合并后的唯一 Markdown（单次解析路径同名同位置）
  images/*               ← 合并后的图片（单次解析路径同名同位置）
  parts/part_01.pdf、parts/part_01/…、parts/part_01_result.zip … ← 仅切分路径产生的中间文件（可追溯，不被下游读取）
        │
        ▼
node_md_img → node_document_split → node_metadata_extract → node_bge_embedding → node_import_milvus（全部不变）
```

---

## 2. 核心流程

### 2.1 端到端步骤（改造后的 `node_pdf_to_md`）

| # | 步骤 | 对应函数 | 说明 |
|---|---|---|---|
| 1 | 登记运行中任务 | `node_pdf_to_md` TODO 1 | `add_running_task(task_id, "node_pdf_to_md")`（不变） |
| 2 | 校验 PDF 与输出目录 | `step_1_validate_and_get_data(state)`（不变） | 返回 `(pdf_path_obj, local_dir_obj)` |
| 3 | 读取页数/书签、归一化限制、生成切分计划 | `step_2_plan_split(pdf_path_obj)`（新增 `@step_log`） | 调 `normalize_split_limits` → 超总页数上限抛 `ValueError` → 读页数、顶层书签 → `plan_pdf_parts`；记录计划日志 |
| 4a | **不切分路径**（`len(parts) == 1`） | `step_2_upload_and_poll(pdf_path_obj)`（保持不变） + `step_3_download_and_extract(zip_url, local_dir_obj / stem, stem)` | 与 M1 现状等价：只新增一行 info 日志「无需切分」；输出路径与数据结构不变 |
| 4b | **切分路径**（`len(parts) > 1`） | `split_pdf_parts(pdf_path_obj, parts, parts_dir)` → 逐片 `step_2_upload_and_poll(part_pdf)` + `step_3_download_and_extract(zip_url, extract_dir, part_stem)`（含重试） → `merge_part_outputs(part_md_paths, local_dir_obj / stem, stem)` | 新增 `@step_log` 子步骤 `split_pdf_parts_step` / `parse_parts_step` / `merge_parts_step`；第 i 片失败重试 1 次，仍失败抛 `RuntimeError("第 i/n 片 PDF 解析失败：…")` |
| 5 | 写回 state | `state["md_path"] = str(md_path_obj)` | `md_path` 仍为 str，指向 `{local_dir}/{stem}/{stem}.md` |
| 6 | 登记已完成任务 | `add_done_task(task_id, "node_pdf_to_md")` | 不变（无论切不切分都只登记一次「PDF转Markdown」） |
| 7 | 返回 state | `return state` | 不变 |

> 下游节点由 `main_graph.py` 按原顺序继续执行，感知不到是否切分过。

### 2.2 切分路径详细时序

```text
node_pdf_to_md
  ├─ step_2_plan_split
  │    total_pages = read_pdf_page_count(pdf)
  │    max_pages, max_total = normalize_split_limits(config.max_pages_per_part, config.max_total_pages)
  │    if total_pages > max_total: raise ValueError("PDF 页数 {total_pages} 超过上限 {max_total}，请手动拆分后再上传")
  │    outline_pages = read_pdf_outline_pages(pdf)          # 仅顶层书签，1-based，去重升序
  │    parts = plan_pdf_parts(total_pages, outline_pages, max_pages)
  │    → log.info：总页数 / 单片上限 / 片数 / 每片起止页 / 切点来源（outline|hard|end）
  ├─ [len(parts) == 1] → 原单次路径
  └─ [len(parts) > 1]
       ├─ split_pdf_parts(pdf, parts, {local_dir}/{stem}/parts)
       │    → parts/part_01.pdf … part_{NN}.pdf（每片起止页与计划一致）
       ├─ for i, (part_pdf, (start, end)) in enumerate(...):
       │      for attempt in 1..2:
       │          try:
       │              zip_url = step_2_upload_and_poll(part_pdf)
       │              extract_dir = parts_dir / f"part_{i:02d}"          # 每次尝试先清理
       │              md = step_3_download_and_extract(zip_url, extract_dir, part_pdf.stem)
       │              break
       │          except Exception as exc:
       │              if attempt == 2: raise RuntimeError(f"第 {i}/{n} 片 PDF 解析失败：{exc}") from exc
       │              logger.warning(...); sleep(PART_RETRY_INTERVAL_SECONDS)
       │      → log.info：第 i/n 片解析完成（页数、耗时、md 路径）
       └─ merge_part_outputs(part_md_paths, target_dir={local_dir}/{stem}, stem)
            → 合并 md 顺序为片顺序，图片合并/去重/重名改写
            → {target_dir}/{stem}.md + {target_dir}/images/*
            → log.info：合并完成（总字符数、图片数、重名改写数、去重数）
```

### 2.3 任务状态与异常

- 任务状态机不变（`api/file_import_service.py` 的 `run_graph` 捕获异常置 `failed` 并写 `error`）。
- 任何一步失败都**向上抛异常**，不吞异常、不降级为空文档。
- 切分与合并全部发生在入库前：任一分片失败时不会产生半截 Milvus/Mongo/MinIO 数据，也不会调用下游节点（与 M1 一致）。
- `running_tasks` 在任务失败后可能残留 `PDF转Markdown`（M1 已知现象，判定以 `status=failed` 为准，不改任务框架）。

---

## 3. 核心处理逻辑

### 3.1 配置与限制归一化

**配置（`common/config/mineru_config.py`）** 在现有 `base_url`、`api_key` 基础上新增两个字段，读取环境变量：

| 字段 | 环境变量 | 默认 | 说明 |
|---|---|---|---|
| `max_pages_per_part` | `MINERU_MAX_PAGES_PER_PART` | `200` | 单片页数上限；**代码层再钳制到 `[1, 200]`**（MinerU 硬上限） |
| `max_total_pages` | `PDF_MAX_TOTAL_PAGES` | `2000` | 单个 PDF 总页数上限，超过直接失败提示手动拆分 |

- 读取方式：内部辅助 `_env_int(name: str, default: int) -> int`，`os.getenv(name)` 为空或无法转 int 时返回默认值（不抛异常）；配置对象只在导入时读取一次（与现有配置一致）。
- 注意：`common/config/__init__.py` 已在导入子模块前统一 `load_dotenv(PROJECT_ROOT/".env")`；**进程已有的环境变量优先于 `.env`**（dotenv 默认不覆盖），因此测试时可临时 `MINERU_MAX_PAGES_PER_PART=4` 启动服务，无需改 `.env`。

**归一化（`utils/pdf_split_utils.py`，纯函数）**：

```text
normalize_split_limits(max_pages_per_part, max_total_pages) -> (int, int)
  page_limit = 200 若 max_pages_per_part 不是 int / 为 None / <= 0；否则 min(max_pages_per_part, 200)
  total_limit = 2000 若 max_total_pages 不是 int / 为 None / <= 0；否则 max_total_pages
  返回 (page_limit, total_limit)
```

> 说明：`normalize_split_limits` 负责「非法/越界回落到安全值」，`mineru_config` 只负责把环境变量解析为 int（失败用默认值），两处都兜底，单测可只测纯函数。

### 3.2 读取 PDF 页数与顶层书签

`read_pdf_page_count(pdf_path: Path) -> int`
- 用 `pypdf.PdfReader(str(pdf_path))` 读取 `len(reader.pages)`；读取异常包装成 `RuntimeError(f"读取 PDF 失败：{exc}")` 抛出；页数为 0 → `ValueError("PDF 页数为 0")`。

`read_pdf_outline_pages(pdf_path: Path) -> list[int]`
- 用 `PdfReader` 取 `reader.outline`；**只遍历顶层条目**（列表元素为 `Destination` 对象；嵌套的 `list` 元素跳过，不把子标题当切点，避免章节层级被切断）。
- 每个顶层条目的页码：`reader.get_destination_page_number(item) + 1`（1-based）；取不到或越界（`<1` 或 `> 总页数`）跳过。
- 返回去重升序的 `list[int]`；`outline` 为空、无书签或任何异常 → 返回 `[]`（**书签读取失败不阻塞主流程**，退化为硬切，记 warning 日志）。
- `doc/儿童性格心理学.pdf`（300 页）实测顶层书签起始页：`[2, 3, 5, 11, 13, 18, 195]`（书名页/版权页/目录/作者简介/序言/上篇/下篇）。

### 3.3 切分计划 `plan_pdf_parts`（纯函数）

```text
plan_pdf_parts(total_pages: int, outline_pages: Sequence[int], max_pages: int) -> list[tuple[int, int]]
```

- 入参：`total_pages ≥ 1`；`max_pages ≥ 1`；`outline_pages` 可空、可为任意顺序/含重复/含越界值（函数内部过滤去重）。`total_pages < 1` 或 `max_pages < 1` → `ValueError`。
- 规则：
  1. 若 `total_pages ≤ max_pages` → 返回 `[(1, total_pages)]`（不切分）。
  2. 否则从 `start = 1` 循环：
     - `limit_end = min(start + max_pages - 1, total_pages)`（当前片最远能到的页）；
     - 若 `limit_end == total_pages` → 追加 `(start, total_pages)` 并结束；
     - 否则在候选页 `{p ∈ outline_pages | start < p ≤ limit_end}` 中取**最大页** `next_start` 作为下一片起点（切在章节起点的前页，保证不切断该章）；
     - 候选中没有 → `next_start = limit_end + 1`（硬切，切点来源 `hard`）；
     - 追加 `(start, next_start - 1)`，`start = next_start`。
- 约束（用例 1 断言）：
  - 每片 `1 ≤ start ≤ end ≤ total_pages`，长度 `≤ max_pages`；
  - 相邻片首尾相接：`parts[i].end + 1 == parts[i+1].start`，首片 `start == 1`，末片 `end == total_pages`（全覆盖、不重叠、不遗漏）；
  - 候选页严格满足 `start < p`，故 `next_start > start`，**不会死循环**；`outline_pages` 里的第 1 页、重复页、越界页被自然忽略；
  - `total_pages > max_pages` 时至少 2 片。
- 示例：

| total | outline_pages | max | 结果 | 说明 |
|---|---|---|---|---|
| 200 | `[]` | 200 | `[(1, 200)]` | 恰好不切 |
| 201 | `[]` | 200 | `[(1, 200), (201, 201)]` | 边界多 1 页 |
| 250 | `[]` | 200 | `[(1, 200), (201, 250)]` | 无书签硬切 |
| 300 | `[]` | 200 | `[(1, 200), (201, 300)]` | 无书签硬切 |
| 300 | `[2, 3, 5, 11, 13, 18, 195]` | 200 | `[(1, 194), (195, 300)]` | **本书**：切在下篇前（outline） |
| 300 | `[1, 50, 200, 201, 260]` | 200 | `[(1, 199), (200, 300)]` | 第 1 页忽略；200 ≤ limit_end 被选中；201/260 超出范围不参与 |
| 260 | `[10, 20]` | 200 | `[(1, 19), (20, 219), (220, 260)]` | 可切多次，片数 > 2 |
| 6 | `[]` | 4 | `[(1, 4), (5, 6)]` | 用例 5 强制切分用的计划 |

> 切点来源日志：`outline`（下一片起点来自书签）/ `hard`（无书签硬切）/ `end`（最后一片到末页）。

### 3.4 拆分 PDF `split_pdf_parts`

```text
split_pdf_parts(pdf_path: Path, parts: Sequence[tuple[int, int]], output_dir: Path) -> list[Path]
```

- 清空并重建 `output_dir`（`shutil.rmtree` 若存在 → `mkdir(parents=True, exist_ok=True)`），保证重复上传/重试幂等。
- 用 `PdfReader(str(pdf_path))` + 每片一个 `PdfWriter()`，按 `(start, end)` 添加页 `range(start - 1, end)`；写出 `output_dir / f"part_{idx:02d}.pdf"`（`idx` 从 1 开始，两位补零，如 `part_01.pdf`、`part_02.pdf`）。
- 拆页或写文件异常 → `RuntimeError(f"拆分 PDF 第 {idx}/{n} 片失败：{exc}")`。
- 返回按片顺序排列的 `list[Path]`（长度与 `parts` 一致）；校验落盘文件页数等于 `end - start + 1`（不符抛 `RuntimeError`）。

### 3.5 单片解析与重试

**复用现有函数（最小改动）**：

- `step_2_upload_and_poll(pdf_path_obj: Path) -> str`：保持现有签名与逻辑不变，只是新增可选参数 `timeout_seconds: int = POLL_TIMEOUT_SECONDS`（默认 600，向后兼容），并把内部 `POLL_TIMEOUT_SECONDS` 换成该参数。
  - **按片放宽轮询超时（已确认）**：整书切分后最大单片可达 200 页，按 6 页约 60s 估算，194 页可能接近或超过 10 分钟。调用方按片页数放宽轮询超时：`per_part_timeout = min(max(POLL_TIMEOUT_SECONDS, 片页数 * 10), 3600)`（194 页 → 1940s，约 32 分钟；6 页 → 600s）；单次解析路径不传该参数，仍默认 600s，行为不变。
- `step_3_download_and_extract(zip_url: str, extract_dir_obj: Path, stem: str) -> Path`：把原实现中写死的 `extract_dir = local_dir_obj / stem` 泛化为**直接使用传入的 `extract_dir_obj`**；zip 保存位置改为 `extract_dir_obj.parent / f"{stem}_result.zip"`（单次路径下 `extract_dir_obj = {local_dir}/{stem}`，zip 仍是 `{local_dir}/{stem}_result.zip`，与 M1 完全一致）；解压、选 MD 的逻辑抽成 `locate_markdown_file(extract_dir_obj, stem)`（优先级：`{stem}.md` → `full.md`（忽略大小写）→ 任意第一个 `*.md`）；无 md → `RuntimeError`；最后重命名为 `extract_dir_obj/{stem}.md` 并返回绝对路径。
  - 切分路径调用时：`extract_dir_obj = {local_dir}/{stem}/parts/part_{i:02d}`，`stem = part_{i:02d}` → 得到 `parts/part_01/part_01.md` 与 `parts/part_01/images/…`。
- 重试：仅对**单片解析全过程**（`step_2_upload_and_poll` + `step_3_download_and_extract`）重试 **1 次**（共 2 次尝试），间隔 `PART_RETRY_INTERVAL_SECONDS = 2`（秒）；每次重试前 `step_3_download_and_extract` 会清理该片 `extract_dir_obj`，无需额外清理。
- 失败文案：最终仍失败 → `RuntimeError(f"第 {i}/{n} 片 PDF 解析失败：{exc}")`（`i` 1-based，`n` 总片数，保留原始异常文本）。
- 重试日志：`logger.warning(f"第 {i}/{n} 片解析失败，第 {attempt} 次，准备重试：{exc}")`；成功日志：`logger.info(f"第 {i}/{n} 片解析完成：页 {start}-{end}，耗时 {cost:.1f}s，md={md_path}")`。
- 常量：`PART_RETRY_TIMES = 1`、`PART_RETRY_INTERVAL_SECONDS = 2`（放 `node_pdf_to_md.py` 顶部，便于测试 monkeypatch 为 0）。

### 3.6 合并 `merge_part_outputs`

```text
merge_part_outputs(part_md_paths: Sequence[str | Path], target_dir: Path, stem: str) -> dict
```

**输入**：按片顺序的 MD 路径列表（各片图片目录为 `Path(md_path).parent / "images"`）；`target_dir = {local_dir}/{stem}`；`stem` 为原文件名去扩展名（`file_title`/文档 `doc_id` 的来源）。

**处理**：
1. **清理目标**：若 `target_dir/images` 存在则 `shutil.rmtree`；若 `target_dir/{stem}.md` 存在则删除；若 `target_dir/{stem}_new.md` 存在则删除（避免上次运行残留）。**不清 `target_dir/parts/`**（保留中间产物便于排查，且下游不读它）。
2. **逐片处理**（按传入顺序，`part_index` 从 1 开始）：
   - 读取该片 MD 文本（utf-8）；记 `chars`、`images_dir = md_path.parent / "images"`。
   - 若 `images_dir` 存在：按**文件名升序**遍历其中文件（只处理 `IMAGE_EXTENSIONS = {".jpg",".jpeg",".png",".gif",".bmp",".webp"}`，非图片跳过并记 warning）：
     - 计算内容哈希 `sha256(文件字节)`；
     - 维护登记表 `used: dict[final_name -> sha256]`：
       - `name` 未用过 → `final_name = name`，拷贝到 `target_dir/images/{name}`，登记 `used[name] = hash`；
       - `name` 已用过且哈希相同 → **去重**，不再拷贝，`dedup_count += 1`（引用仍指向同一文件，无需改写）；
       - `name` 已用过但哈希不同 → `final_name = f"p{part_index:02d}_{name}"`（如 `p02_img_01.jpg`），拷贝到 `target_dir/images/{final_name}`，登记 `used[final_name] = hash`，`renamed_count += 1`；并在**当前片 MD 文本**中把所有指向该 `name` 的图片引用路径改成 `final_name`：
         - 正则：`r"(!\[[^\]]*\]\()([^)]*?" + re.escape(name) + r")(\))"` → 在 group(2) 中把文件名替换为 `final_name`（保留 `images/` 等相对前缀，例如 `![图](images/x.jpg)` → `![图](images/p02_x.jpg)`）；
         - 只改当前片的 MD，其他片指向的是自己的文件，不受影响。
   - 目标 `images/` 目录仅在**首次实际拷贝图片时**创建（`mkdir(parents=True, exist_ok=True)`）。
3. **拼接 Markdown**：`merged = "\n\n".join(part_text.strip() for part_text in part_texts if part_text.strip())`；不添加人工标题、页码或分隔符，不改正文内容；写入 `target_dir/{stem}.md`（utf-8，`newline="\n"`）。
4. **返回摘要 dict**：

| 键 | 类型 | 含义 |
|---|---|---|
| `md_path` | `str` | 合并后 `{target_dir}/{stem}.md` 的绝对路径 |
| `part_count` | `int` | 分片数 |
| `total_chars` | `int` | 合并后 Markdown 字符数（拼接后） |
| `image_count` | `int` | 实际写入 `images/` 的图片文件数（去重后、含改名后的） |
| `renamed_count` | `int` | 同名不同内容而改名的图片数 |
| `dedup_count` | `int` | 同名同内容被去重的图片数 |

- 任一片 MD 不存在/读取失败 → `RuntimeError(f"合并分片 Markdown 失败：{md_path} 不存在")`；拷贝/写文件异常 → `RuntimeError(f"合并分片结果失败：{exc}")`。
- **与下游兼容性**：合并后 `{stem}.md` 的图片引用均为 `images/<final_name>`，`{stem}/images/<final_name>` 均存在；`node_md_img.step_2_scan_images` 按文件名正则匹配，去重后每张图在 md 中至少被引用一次、改名后的引用已同步，因此摘要/上传/替换逻辑无需改动。

### 3.7 `node_pdf_to_md` 节点编排（7 步 TODO 保持）

| TODO | 动作 | 说明 |
|---|---|---|
| 1 | `add_running_task(task_id, "node_pdf_to_md")` | 不变 |
| 2 | `pdf_path_obj, local_dir_obj = step_1_validate_and_get_data(state)` | 不变 |
| 3 | `total_pages, parts = step_2_plan_split(pdf_path_obj)` | 新增 `@step_log("pdf_to_md.step_2_plan_split")`；内部完成 §3.1–§3.3；记录日志：总页数、单片上限、总页数上限、片数、每片起止页 + 来源（`outline`/`hard`/`end`） |
| 4 | `md_path_obj = step_3_parse_and_merge(pdf_path_obj, local_dir_obj, pdf_path_obj.stem, parts, total_pages)` | 新增 `@step_log("pdf_to_md.step_3_parse_and_merge")`；内部：`len(parts)==1` → 原单次路径（`step_2_upload_and_poll` + `step_3_download_and_extract(zip_url, local_dir_obj / stem, stem)`，并 `logger.info("PDF 共 X 页 ≤ 单片上限 Y，无需切分")`）；否则 → 拆分子步骤（`split_pdf_parts_step`、`parse_parts_step`、`merge_parts_step`，均为模块内带 `@step_log` 子函数，便于日志 7 步结构清晰）+ `merge_part_outputs` |
| 5 | `state["md_path"] = str(md_path_obj)` | 必须是 str（不变） |
| 6 | `add_done_task(task_id, "node_pdf_to_md")` | 不变；日志 `PDF 转 Markdown 完成：{state['md_path']}`（切分时额外输出合并摘要） |
| 7 | `return state` | 不变 |

**子步骤函数清单（都在 `node_pdf_to_md.py` 内，`@step_log`）**：
- `step_2_plan_split(pdf_path_obj) -> tuple[int, list[tuple[int, int]]]`
- `step_3_parse_and_merge(pdf_path_obj, local_dir_obj, stem, parts, total_pages) -> Path`
- `split_pdf_parts_step(pdf_path_obj, parts, parts_dir) -> list[Path]`：调 `split_pdf_parts` 并记日志
- `parse_parts_step(part_pdfs, parts, parts_dir) -> list[Path]`：逐片解析（含重试），返回各片 md 路径
- `merge_parts_step(part_md_paths, target_dir, stem) -> Path`：调 `merge_part_outputs`、记合并摘要日志、返回 `Path(summary["md_path"])`

### 3.8 异常与降级汇总

| 场景 | 处理 | 结果 |
|---|---|---|
| 页数 > `max_total_pages` | `step_2_plan_split` 抛 `ValueError("PDF 页数 {total} 超过上限 {max_total}，请手动拆分后再上传")` | 任务 `failed`，不调 MinerU |
| `pypdf` 读取 PDF 失败/页数 0 | `RuntimeError("读取 PDF 失败：…")` / `ValueError("PDF 页数为 0")` | 任务 `failed` |
| 书签为空/读取异常 | 返回 `[]`，退化为硬切（warning 日志） | 正常继续 |
| 拆页失败/页数校验不符 | `RuntimeError("拆分 PDF 第 i/n 片失败：…")` | 任务 `failed`，不调 MinerU |
| 某片解析异常（网络/MinerU 失败/解压失败/无 md） | 重试 1 次（间隔 2s）；仍失败 → `RuntimeError("第 i/n 片 PDF 解析失败：…")` | 任务 `failed`，不合并、不写库 |
| 合并时图片同名同内容 | 去重保留一份，不改引用 | 正常继续 |
| 合并时图片同名不同内容 | 改名 `p{NN}_{name}` 并改当前片 md 引用 | 正常继续 |
| 非图片文件在 images 目录 | 跳过 + warning | 正常继续 |

---

## 4. 数据结构

### 4.1 配置对象（`common/config/mineru_config.py`）

| 字段 | 类型 | 默认 | 来源 | 谁用 |
|---|---|---|---|---|
| `base_url` | `str` | `""` | `MINERU_BASE_URL` | 现有逻辑（不变） |
| `api_key` | `str` | `""` | `MINERU_API_TOKEN` | 现有逻辑（不变） |
| `max_pages_per_part` | `int` | `200` | `MINERU_MAX_PAGES_PER_PART`（非法/空→默认） | `node_pdf_to_md.step_2_plan_split` → `normalize_split_limits` |
| `max_total_pages` | `int` | `2000` | `PDF_MAX_TOTAL_PAGES`（非法/空→默认） | 同上 |

### 4.2 `ImportGraphState`（不改）

- 新增字段：**无**；`state` 仍只写 `md_path`（str）。切分计划、分片路径、合并摘要都是节点内局部变量，不写入 state。
- 下游读取的 `md_path`、`md_content`、`file_title`、`local_dir`、`task_id` 含义不变。

### 4.3 切分计划与中间数据（函数内结构）

- 切分计划：`list[tuple[int, int]]`，元素 `(start_page, end_page)`，1-based、闭区间、按页升序、首尾相接。
- 分片文件：`{local_dir}/{stem}/parts/part_{01..NN}.pdf`。
- 分片解析目录：`{local_dir}/{stem}/parts/part_{01..NN}/`（内含该片 MinerU 解压的全部文件：`part_XX.md`、`images/`、origin pdf 等）；zip 为 `parts/part_XX_result.zip`。
- 合并摘要 `dict`：键见 §3.6 表（`md_path`、`part_count`、`total_chars`、`image_count`、`renamed_count`、`dedup_count`）。

### 4.4 输出目录结构（单次路径 vs 切分路径）

```text
{local_dir}/
├─ {stem}.pdf                     ← 原始 PDF（不变）
├─ 单次路径（页数 ≤ 上限，与 M1 完全一致）：
│    {stem}/
│      ├─ {stem}.md               ← MinerU 产物（md_path）
│      ├─ images/*                ← 图片（供 node_md_img 扫描）
│      └─ （MinerU 其他产物、{stem}_result.zip）
└─ 切分路径（页数 > 上限）：
     {stem}/
       ├─ {stem}.md               ← 合并后的唯一 Markdown（md_path，与单次路径同名同位置）
       ├─ images/*                ← 合并后的图片（去重/改名后，与单次路径同位置）
       └─ parts/
            ├─ part_01.pdf、part_02.pdf …
            ├─ part_01_result.zip、part_02_result.zip …
            ├─ part_01/（含 part_01.md、images/、MinerU 其他产物）
            └─ part_02/ …
```

### 4.5 外部存储

- **Milvus**（`parenting_chunks` / `parenting_docs`）、**MongoDB**（`chat_history`）、**MinIO**（`raw/`、`images/`）：结构、字段、对象键全部不变。
- 切分路径下 `node_md_img` 仍按 `md_path.parent / "images"` 扫描、按 `file_title` 上传 `images/{file_title}/{img_name}`，与单次路径一致；`parts/` 目录不会被任何下游节点扫描。

---

## 5. 接口设计

### 5.1 `utils/pdf_split_utils.py`（新增，函数级接口）

| 函数 | 入参 | 返回 | 异常 | 说明 |
|---|---|---|---|---|
| `normalize_split_limits` | `max_pages_per_part: int \| None`、`max_total_pages: int \| None` | `tuple[int, int]` | 无 | 纯函数；非法/None/≤0 回落 200 / 2000；单片上限钳制 ≤ 200 |
| `read_pdf_page_count` | `pdf_path: Path` | `int` | `RuntimeError`（读取失败）、`ValueError`（0 页） | 用 `pypdf` |
| `read_pdf_outline_pages` | `pdf_path: Path` | `list[int]` | 无（异常 → `[]` + warning） | 仅顶层书签起始页，1-based，去重升序 |
| `plan_pdf_parts` | `total_pages: int`、`outline_pages: Sequence[int]`、`max_pages: int` | `list[tuple[int, int]]` | `ValueError` | 纯函数；切分计划（§3.3） |
| `split_pdf_parts` | `pdf_path: Path`、`parts: Sequence[tuple[int, int]]`、`output_dir: Path` | `list[Path]` | `RuntimeError` | 清空并重建 `output_dir`，输出 `part_XX.pdf`（§3.4） |
| `locate_markdown_file` | `extract_dir: Path`、`prefer_stem: str` | `Path` | `RuntimeError` | 选 MD 优先级：`{stem}.md` → `full.md` → 第一个 `*.md` |
| `merge_part_outputs` | `part_md_paths: Sequence[str \| Path]`、`target_dir: Path`、`stem: str` | `dict`（摘要） | `RuntimeError` | 合并 md + 图片（§3.6） |

- 模块内常量：`MINERU_HARD_PAGE_LIMIT = 200`、`DEFAULT_MAX_PAGES_PER_PART = 200`、`DEFAULT_MAX_TOTAL_PAGES = 2000`、`IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}`。
- 本文件**不做网络请求、不读环境变量、不写日志（除少量 warning 可用 `common.logging.logger`）**，便于单测。

### 5.2 `processor/import_processor/nodes/node_pdf_to_md.py`（修改）

| 函数 | 入参 | 返回 | 说明 |
|---|---|---|---|
| `step_1_validate_and_get_data(state)` | state | `(pdf_path_obj, local_dir_obj)` | 不变（`@step_log`） |
| `step_2_plan_split(pdf_path_obj)` | `Path` | `(total_pages, parts)` | 新增 `@step_log`；归一化限制、总页数上限校验、读页数/书签、`plan_pdf_parts`、计划日志 |
| `step_2_upload_and_poll(pdf_path_obj, timeout_seconds=POLL_TIMEOUT_SECONDS)` | `Path`、`int` | `str`（zip_url） | 原逻辑不变；新增可选超时参数（见 §3.5 按片放宽轮询超时） |
| `step_3_download_and_extract(zip_url, extract_dir_obj, stem)` | `str`、`Path`、`str` | `Path`（md） | 泛化：直接解压到 `extract_dir_obj`；zip 存 `extract_dir_obj.parent/{stem}_result.zip`；选 MD 调 `locate_markdown_file` |
| `step_3_parse_and_merge(pdf_path_obj, local_dir_obj, stem, parts, total_pages)` | … | `Path`（最终 md） | 新增 `@step_log`；单次/切分两路编排 |
| `split_pdf_parts_step(pdf_path_obj, parts, parts_dir)` | … | `list[Path]` | `@step_log`；调 `split_pdf_parts` + 日志 |
| `parse_parts_step(part_pdfs, parts, parts_dir)` | … | `list[Path]` | `@step_log`；逐片解析 + 重试 1 次 + 日志；返回各片 md 路径 |
| `merge_parts_step(part_md_paths, target_dir, stem)` | … | `Path` | `@step_log`；调 `merge_part_outputs` + 摘要日志 |
| `node_pdf_to_md(state)` | `ImportGraphState` | `ImportGraphState` | `@node_log` + 7 步 TODO 不变 |

- 模块常量：`POLL_TIMEOUT_SECONDS = 600`、`POLL_INTERVAL_SECONDS = 3`、`HTTP_TIMEOUT_SECONDS = 60`、`UPLOAD_TIMEOUT_SECONDS = 120`（保留），新增 `PART_RETRY_TIMES = 1`、`PART_RETRY_INTERVAL_SECONDS = 2`、`MIN_PART_POLL_TIMEOUT_PER_PAGE = 10`、`MAX_PART_POLL_TIMEOUT = 3600`。
- 超时计算：`per_part_timeout = min(max(POLL_TIMEOUT_SECONDS, (end - start + 1) * MIN_PART_POLL_TIMEOUT_PER_PAGE), MAX_PART_POLL_TIMEOUT)`；单次路径用默认 600s。

### 5.3 配置 / 环境变量（`.env.example` 追加，`.env` 不改）

| 变量 | 默认 | 说明 |
|---|---|---|
| `MINERU_MAX_PAGES_PER_PART` | `200` | 单片页数上限；超过 200 按 200 处理，≤0/非法按 200 |
| `PDF_MAX_TOTAL_PAGES` | `2000` | 总页数上限；超过直接失败提示手动拆分 |

```dotenv
# ---- PDF 切分（M1A）----
# 单片页数上限（MinerU 单文件硬上限 200，代码钳制 <= 200；<=0 或非法按 200）
MINERU_MAX_PAGES_PER_PART=200
# 单个 PDF 总页数上限，超过直接失败并提示手动拆分
PDF_MAX_TOTAL_PAGES=2000
```

### 5.4 HTTP 接口

- 8000（`/import`、`/upload`、`/status/{task_id}`、`/import.html`）与 8001 全部接口：**无变化**（请求/响应字段、状态值、错误文案不变）。

---

## 6. 程序文件清单

### 6.1 新增

| 文件 | 职责 |
|---|---|
| `utils/pdf_split_utils.py` | 切分限制归一化、PDF 页数/顶层书签读取、切分计划、拆页、MD 定位、MD+图片合并（全部纯本地函数，可单测） |

### 6.2 修改

| 文件 | 改动 |
|---|---|
| `common/config/mineru_config.py` | `MineruConfig` 新增 `max_pages_per_part`、`max_total_pages`；内部 `_env_int` 解析环境变量（非法/空回默认） |
| `processor/import_processor/nodes/node_pdf_to_md.py` | 新增 `step_2_plan_split`、`step_3_parse_and_merge`、`split_pdf_parts_step`、`parse_parts_step`、`merge_parts_step`；`step_2_upload_and_poll` 加可选 `timeout_seconds`；`step_3_download_and_extract` 泛化 `extract_dir_obj` 并复用 `locate_markdown_file`；`node_pdf_to_md` 改按 §3.7 编排（`@node_log` + 7 步 TODO 保留） |
| `.env.example` | 追加 §5.3 两个变量与注释（`.env` 不改） |
| `pyproject.toml`、`uv.lock` | `uv add pypdf`（仅拆页/读书签，纯 Python，不新增系统依赖） |
| `docs/03-SPEC-M1A-大PDF切分导入.md` | 本文件：验收后回填「验收记录」 |
| `docs/00-决策记录.md`、`CLAUDE.md`、`.claude/skills/dev-conventions/SKILL.md` | 实现验收后再更新（登记 D22、文档地图、规范沉淀）；**实现前不改** |

### 6.3 明确不改

`api/file_import_service.py`、`page/import.html`、`processor/import_processor/state.py`、`processor/import_processor/main_graph.py`、`processor/import_processor/nodes/node_entry.py`、`node_md_img.py`、`node_document_split.py`、`node_metadata_extract.py`、`node_bge_embedding.py`、`node_import_milvus.py`、`utils/task_utils.py`、`common/constants/*`、所有 M2/M3 文件（`api/query_service.py`、`page/chat.html`、`page/content.html`、`processor/query_processor/**`）、所有 `docs/` 已审核文档（本 SPEC 与验收回填除外）。

### 6.4 依赖

| 依赖 | 用途 | 安装方式 |
|---|---|---|
| `pypdf` | 读 PDF 页数与顶层书签、按页拆分 PDF | `uv add pypdf`（由 Claude Code 执行，需用户确认） |

---

## 7. 函数说明

### 7.1 `utils/pdf_split_utils.py`

- **`normalize_split_limits(max_pages_per_part, max_total_pages) -> tuple[int, int]`**
  - 入参：两个可能为 `None`/任意 int 的值（来自 `mineru_config`）。
  - 返回：`(page_limit, total_limit)`；`page_limit ∈ [1, 200]`，`total_limit ≥ 1`。
  - 异常：无（纯函数）。
- **`read_pdf_page_count(pdf_path: Path) -> int`**
  - 入参：PDF 路径；返回：页数（≥1）；异常：文件读不了/加密/损坏 → `RuntimeError("读取 PDF 失败：…")`；0 页 → `ValueError("PDF 页数为 0")`。
- **`read_pdf_outline_pages(pdf_path: Path) -> list[int]`**
  - 入参：PDF 路径；返回：顶层书签起始页（1-based，去重升序）；任何异常/无书签 → `[]`，并 `logger.warning` 记录一次。
  - 调用关系：仅 `node_pdf_to_md.step_2_plan_split` 调用。
- **`plan_pdf_parts(total_pages, outline_pages, max_pages) -> list[tuple[int, int]]`**
  - 纯函数，无 I/O；算法见 §3.3；`total_pages < 1` 或 `max_pages < 1` → `ValueError`。
- **`split_pdf_parts(pdf_path, parts, output_dir) -> list[Path]`**
  - 清空重建 `output_dir`；每片写 `part_{idx:02d}.pdf`；校验每片页数；异常 → `RuntimeError`。
- **`locate_markdown_file(extract_dir: Path, prefer_stem: str) -> Path`**
  - 选 MD：`extract_dir.rglob("*.md")` 中优先 `prefer_stem.md` → `full.md`（忽略大小写）→ 第一个；无 → `RuntimeError("解压目录中没有 Markdown 文件：{extract_dir}")`。
- **`merge_part_outputs(part_md_paths, target_dir, stem) -> dict`**
  - 处理步骤与返回摘要见 §3.6；合并后 `{target_dir}/{stem}.md` 与 `{target_dir}/images/` 即下游唯一输入；异常 → `RuntimeError`。

### 7.2 `node_pdf_to_md.py` 子步骤

- **`step_2_plan_split(pdf_path_obj) -> (total_pages, parts)`**：`normalize_split_limits(mineru_config.max_pages_per_part, mineru_config.max_total_pages)` → `total > max_total` 抛 `ValueError` → `read_pdf_page_count` → `read_pdf_outline_pages` → `plan_pdf_parts` → 日志（`logger.info(f"PDF 切分计划：总页数={total}，单片上限={max_pages}，片数={len(parts)}，计划={parts}")`，并对每片输出起点来源 `outline`/`hard`/`end`）。
- **`step_3_parse_and_merge(pdf_path_obj, local_dir_obj, stem, parts, total_pages) -> Path`**：
  - `len(parts) == 1`：`logger.info(...无需切分...)` → `zip_url = step_2_upload_and_poll(pdf_path_obj)` → `return step_3_download_and_extract(zip_url, local_dir_obj / stem, stem)`。
  - `len(parts) > 1`：`parts_dir = local_dir_obj / stem / "parts"` → `part_pdfs = split_pdf_parts_step(...)` → `part_mds = parse_parts_step(part_pdfs, parts, parts_dir)` → `return merge_parts_step(part_mds, local_dir_obj / stem, stem)`。
- **`split_pdf_parts_step(pdf_path_obj, parts, parts_dir) -> list[Path]`**：调 `split_pdf_parts`；`logger.info` 列出生成的分片文件名与页数范围。
- **`parse_parts_step(part_pdfs, parts, parts_dir) -> list[Path]`**：按片串行；每片最多 `1 + PART_RETRY_TIMES` 次尝试（间隔 `PART_RETRY_INTERVAL_SECONDS`）；每次 `extract_dir = parts_dir / f"part_{idx:02d}"`；超时按片页数计算（§5.2）；成功 append md 路径并记耗时日志；最终失败抛 `RuntimeError("第 {idx}/{n} 片 PDF 解析失败：{exc}")`。
- **`merge_parts_step(part_md_paths, target_dir, stem) -> Path`**：调 `merge_part_outputs`；`logger.info(f"分片结果合并完成：片数={...}，字符数={...}，图片数={...}，重名改写={...}，去重={...}，md={...}")`；返回 `Path(summary["md_path"])`。

---

## 8. 伪代码

### 8.1 `plan_pdf_parts`

```text
FUNCTION plan_pdf_parts(total_pages, outline_pages, max_pages):
    IF total_pages < 1 OR max_pages < 1:
        RAISE ValueError("total_pages 与 max_pages 必须 >= 1")
    IF total_pages <= max_pages:
        RETURN [(1, total_pages)]

    candidates = sorted(set(p for p in outline_pages if 1 <= p <= total_pages))
    parts = []
    start = 1
    WHILE start <= total_pages:
        limit_end = min(start + max_pages - 1, total_pages)
        IF limit_end == total_pages:
            parts.append((start, total_pages))
            BREAK
        in_range = [p for p in candidates if start < p <= limit_end]
        IF in_range:
            next_start = max(in_range)
        ELSE:
            next_start = limit_end + 1
        parts.append((start, next_start - 1))
        start = next_start
    RETURN parts
```

### 8.2 `split_pdf_parts`

```text
FUNCTION split_pdf_parts(pdf_path, parts, output_dir):
    IF output_dir.exists(): shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    reader = PdfReader(str(pdf_path))            # 异常 → RuntimeError("拆分 PDF 失败：...")
    result = []
    n = len(parts)
    FOR idx, (start, end) IN enumerate(parts, start=1):
        TRY:
            writer = PdfWriter()
            FOR page_no IN range(start - 1, end):
                writer.add_page(reader.pages[page_no])
            out = output_dir / f"part_{idx:02d}.pdf"
            WITH open(out, "wb") AS f: writer.write(f)
            IF read_pdf_page_count(out) != end - start + 1:
                RAISE RuntimeError("页数校验失败")
            result.append(out)
        EXCEPT Exception AS exc:
            RAISE RuntimeError(f"拆分 PDF 第 {idx}/{n} 片失败：{exc}") FROM exc
    RETURN result
```

### 8.3 `step_3_download_and_extract`（泛化后）

```text
FUNCTION step_3_download_and_extract(zip_url, extract_dir_obj, stem):
    response = requests.get(zip_url, timeout=HTTP_TIMEOUT_SECONDS)
    非 200 → RuntimeError
    zip_path = extract_dir_obj.parent / f"{stem}_result.zip"
    zip_path.write_bytes(response.content)
    IF extract_dir_obj.exists(): 删除（文件 unlink / 目录 rmtree）
    extract_dir_obj.mkdir(parents=True, exist_ok=True)
    shutil.unpack_archive(zip_path, extract_dir_obj)      # 异常 → RuntimeError("解压 MinerU 结果失败：...")
    target_md = locate_markdown_file(extract_dir_obj, stem)
    final_md_path = extract_dir_obj / f"{stem}.md"
    IF target_md.resolve() != final_md_path.resolve():
        若 final_md_path 存在先删除；target_md.rename(final_md_path)
    RETURN final_md_path.resolve()
```

### 8.4 `merge_part_outputs`

```text
FUNCTION merge_part_outputs(part_md_paths, target_dir, stem):
    images_target = target_dir / "images"
    IF images_target.exists(): shutil.rmtree(images_target)
    FOR old IN [target_dir / f"{stem}.md", target_dir / f"{stem}_new.md"]:
        IF old.exists(): old.unlink()

    used = {}                    # final_name -> sha256
    merged_texts = []
    renamed = dedup = image_count = 0

    FOR part_index, md_path IN enumerate(map(Path, part_md_paths), start=1):
        IF NOT md_path.is_file():
            RAISE RuntimeError(f"合并分片 Markdown 失败：{md_path} 不存在")
        text = md_path.read_text(encoding="utf-8")
        images_dir = md_path.parent / "images"
        IF images_dir.is_dir():
            FOR img IN sorted(images_dir.iterdir()):
                IF not img.is_file() OR img.suffix.lower() not in IMAGE_EXTENSIONS:
                    IF img.is_file(): logger.warning(...)
                    CONTINUE
                digest = sha256(img.read_bytes())
                name = img.name
                IF name not in used:
                    final_name = name
                ELIF used[name] == digest:
                    dedup += 1
                    CONTINUE
                ELSE:
                    final_name = f"p{part_index:02d}_{name}"
                    renamed += 1
                    text = re.sub(
                        r"(!\[[^\]]*\]\()([^)]*?" + re.escape(name) + r")(\))",
                        lambda m: m.group(1) + m.group(2).replace(name, final_name) + m.group(3),
                        text,
                    )
                images_target.mkdir(parents=True, exist_ok=True)
                shutil.copy2(img, images_target / final_name)
                used[final_name] = digest
                image_count += 1
        merged_texts.append(text.strip())

    merged = "\n\n".join(t for t in merged_texts if t)
    final_md = target_dir / f"{stem}.md"
    final_md.write_text(merged, encoding="utf-8", newline="\n")
    RETURN {
        "md_path": str(final_md.resolve()),
        "part_count": len(part_md_paths),
        "total_chars": len(merged),
        "image_count": image_count,
        "renamed_count": renamed,
        "dedup_count": dedup,
    }
```

### 8.5 `node_pdf_to_md` 主流程

```text
@node_log("node_pdf_to_md")
FUNCTION node_pdf_to_md(state):
    # TODO 1. 登记运行中任务
    task_id = state.get("task_id", "")
    add_running_task(task_id, "node_pdf_to_md")

    # TODO 2. 校验 PDF 与输出目录
    pdf_path_obj, local_dir_obj = step_1_validate_and_get_data(state)

    # TODO 3. 读取页数/书签并生成切分计划
    total_pages, parts = step_2_plan_split(pdf_path_obj)

    # TODO 4. 单次解析或（切分 → 逐片解析 → 合并）
    md_path_obj = step_3_parse_and_merge(
        pdf_path_obj, local_dir_obj, pdf_path_obj.stem, parts, total_pages
    )

    # TODO 5. 写回 state
    state["md_path"] = str(md_path_obj)

    # TODO 6. 登记已完成任务
    add_done_task(task_id, "node_pdf_to_md")
    logger.info(f"[{task_id}] PDF 转 Markdown 完成：{state['md_path']}")

    # TODO 7. 返回 state
    RETURN state
```

---

## 9. 验收用例

### 9.0 前置与依赖说明

| 项 | 说明 |
|---|---|
| 项目根目录 | `D:\Project\project_02\parenting_brain` |
| 本地用例（无需外部服务） | 用例 1、2、3、4、8、9：只依赖 `.venv`（需先 `uv add pypdf`）；不访问网络/中间件 |
| 真实用例（需外部服务） | 用例 5、6、7、10：需虚拟机开机、Milvus/MinIO/Mongo 可用、MinerU 在线 API 与百炼 VLM 可用、`.env` 完整；导入服务 `api/file_import_service.py`（8000）；用例 10 另需 8001 服务 |
| 代理提醒 | 主机若设置 `HTTP_PROXY`/`HTTPS_PROXY`，启动服务与脚本前清空或设置 `NO_PROXY=127.0.0.1,localhost,::1,192.168.74.129`；虚拟机开机后 Milvus 需等约 30–60 秒（`http://192.168.74.129:9091/healthz` 返回 200）再连接 |
| 测试数据 | `doc/儿童性格心理学_节选.pdf`（6 页含 2 图，M1 用例 2 用）、`doc/儿童性格心理学.pdf`（300 页，顶层书签 `[2,3,5,11,13,18,195]`） |
| 环境变量覆盖 | 通过 shell 环境变量覆盖 `MINERU_MAX_PAGES_PER_PART` / `PDF_MAX_TOTAL_PAGES` 后**新启动** 8000 服务生效（进程环境变量优先于 `.env`），测试完恢复正常启动，不改 `.env` |
| 失败基线 | 当前库内已有 `儿童性格心理学_节选`（6 条 chunk）与 `孩子发脾气时的家庭应对方法`（9 条 chunk）；用例 5/7 重传节选会覆盖同 `file_title` 的旧数据，执行前先记录基线 `chunk_id`/标题序列，执行后对比 |

### 用例 1（正常 / 纯函数）：`plan_pdf_parts` 切分计划

- **输入与期望**：

| total | outline_pages | max | 期望 |
|---|---|---|---|
| 200 | `[]` | 200 | `[(1, 200)]` |
| 201 | `[]` | 200 | `[(1, 200), (201, 201)]` |
| 250 | `[]` | 200 | `[(1, 200), (201, 250)]` |
| 300 | `[]` | 200 | `[(1, 200), (201, 300)]` |
| 300 | `[2, 3, 5, 11, 13, 18, 195]` | 200 | `[(1, 194), (195, 300)]` |
| 300 | `[1, 50, 200, 201, 260]` | 200 | `[(1, 199), (200, 300)]` |
| 260 | `[10, 20]` | 200 | `[(1, 19), (20, 219), (220, 260)]` |
| 6 | `[]` | 4 | `[(1, 4), (5, 6)]` |
| 0 | `[]` | 200 | 抛 `ValueError` |
| 300 | `[]` | 0 | 抛 `ValueError` |

- **不变量断言**（对上表每个正常结果）：`parts[0][0] == 1`；`parts[-1][1] == total`；相邻 `parts[i][1] + 1 == parts[i+1][0]`；每片 `end - start + 1 <= max`；若 `total > max` 则 `len(parts) >= 2`。
- **验证方式**：`.venv` 直接 `from utils.pdf_split_utils import plan_pdf_parts` 跑断言；不落临时测试文件（用完即删）。

### 用例 2（正常 / 本地）：限制归一化、页数与顶层书签读取

- **输入与期望**：
  - `normalize_split_limits(None, None) == (200, 2000)`；`(500, 5000) == (200, 5000)`；`(4, None) == (4, 2000)`；`(0, -1) == (200, 2000)`；`(200, 2000) == (200, 2000)`。
  - `read_pdf_page_count(doc/儿童性格心理学.pdf) == 300`；`read_pdf_outline_pages(...)` 返回顶层书签起始页且包含 `[2, 3, 5, 11, 13, 18, 195]`（升序去重）。
  - `read_pdf_page_count(doc/儿童性格心理学_节选.pdf) == 6`；结合 `plan_pdf_parts(6, read_pdf_outline_pages(节选), 4) == [(1, 4), (5, 6)]`。
- **验证方式**：`.venv` 脚本输出实际返回值与期望比对。

### 用例 3（正常 / 本地）：`merge_part_outputs` 合并、去重、重名改写

- **输入**：在临时目录构造 `part_01/part_01.md`、`part_01/images/x.jpg`（内容 A）、`part_01/images/y.jpg`（内容 C）；`part_02/part_02.md`、`part_02/images/x.jpg`（内容 B）、`part_02/images/y.jpg`（内容 C）、`part_02/images/z.jpg`（内容 D）；两份 md 均含 `![图](images/x.jpg)`，part_02 md 另含 `![图](images/y.jpg)`；md 首尾带空行。
- **期望**：
  - `{target}/{stem}.md` 内容 == `part_01.strip() + "\n\n" + part_02.strip()`；
  - `{target}/images` 下 4 个文件：`x.jpg`(A)、`y.jpg`(C)、`z.jpg`(D)、`p02_x.jpg`(B)；
  - part_01 md 引用仍为 `images/x.jpg`；part_02 md 中 x 引用变为 `images/p02_x.jpg`，y 引用不变；
  - 摘要：`part_count=2`、`renamed_count=1`、`dedup_count=1`、`image_count=4`、`total_chars == len(merged)`、`md_path` 为最终 md 绝对路径；
  - 另测：两片都无 `images/` 时只合并 md、`image_count=0`、不创建 `images/` 目录；`part_md_paths` 中出现不存在的 md → 抛 `RuntimeError`。
- **验证方式**：临时目录脚本（`tempfile`），跑完清理。

### 用例 4（异常 / mock）：单片失败重试与失败原子性

- **输入**：monkeypatch `node_pdf_to_md.step_2_upload_and_poll`、`node_pdf_to_md.PART_RETRY_INTERVAL_SECONDS = 0`，使用假的 `step_3_download_and_extract` 返回假 md（或在临时目录走真实 extract 逻辑）。
  - 场景 A：第 1 次调用抛 `RuntimeError("MinerU 临时异常")`，第 2 次返回 `"http://fake/zip"` → 该片成功，调用次数 == 2，日志含重试 warning。
  - 场景 B：两片中的第 2 片两次都抛异常 → `parse_parts_step` 抛 `RuntimeError`，消息包含 `第 2/2 片 PDF 解析失败` 与原始异常文本；`merge_part_outputs` 未被调用；`state` 未写 `md_path`；`node_pdf_to_md` 整体向上抛（不吞）。
- **结果标注**：mock 验证只能写「部分验证（mock）」。

### 用例 5（正常 / 真实）：强制切分端到端（节选 6 页，阈值 4）

- **前置**：虚拟机与 8000 服务；启动服务前 shell 设置 `MINERU_MAX_PAGES_PER_PART=4`；记录基线：Milvus `parenting_chunks` 中 `file_title == "儿童性格心理学_节选"` 的 6 条切片 `chunk_id` 与 `title` 序列、`parenting_docs` 中该 doc 的 `chunk_count=6`。
- **输入**：`POST /upload` 上传 `doc/儿童性格心理学_节选.pdf`。
- **期望**：
  - `/status` 最终 `status=completed`，`done_tasks` 含 `PDF转Markdown`、`图片摘要处理`、`文档切分`、`元数据抽取`、`向量生成`、`导入向量库`（每项一次）；
  - 日志：`PDF 切分计划：总页数=6，单片上限=4，片数=2，计划=[(1, 4), (5, 6)]`；第 1 片切点来源 `hard`、第 2 片 `end`；两片解析完成日志（页数 4 / 2）；合并摘要日志（片数=2，图片数=2，重名改写=0，去重=0）；
  - 产物：`output/{yyyymmdd}/{task_id}/儿童性格心理学_节选/parts/part_01.pdf`、`part_02.pdf` 存在；`parts/part_01/part_01.md`、`parts/part_02/part_02.md` 存在；最终 `儿童性格心理学_节选/儿童性格心理学_节选.md` 存在且非空；`images/` 下 2 张图；
  - **数据效果与不切分基线一致**：切后 `parenting_chunks` 该文档仍 6 条，`chunk_id` 为 `儿童性格心理学_节选#0000`…`#0005` 连续，`title` 序列与基线逐项一致；`parenting_docs` 1 条且 `chunk_count=6`；MinIO `images/儿童性格心理学_节选/` 下 2 个对象；`_new.md` 中 2 处图片链接为 `![摘要](http://192.168.74.129:9000/.../images/儿童性格心理学_节选/...jpg)`。
- **说明**：重传同一 `file_title` 会覆盖旧切片（M1 用例 3 幂等约定），基线用于对比标题序列不变。

### 用例 6（正常 / 真实）：整本 300 页 PDF（默认阈值 200）端到端

- **前置**：虚拟机与 8000 服务，使用默认阈值（不设覆盖变量，`MINERU_MAX_PAGES_PER_PART` 未配置 → 200）；MinerU 可用。
- **输入**：`POST /upload` 上传 `doc/儿童性格心理学.pdf`（300 页、7.2MB）。
- **期望**：
  - 日志：`总页数=300，单片上限=200，片数=2，计划=[(1, 194), (195, 300)]`；第 1 片切点来源 `outline`（下一片起点 195 来自顶层书签「下篇」），第 2 片来源 `end`；
  - 产物：`parts/part_01.pdf`（194 页）、`parts/part_02.pdf`（106 页），各自 `parts/part_0X/part_0X.md` 与 `images/` 存在；最终 `儿童性格心理学/儿童性格心理学.md` 非空，`images/` 为两片合并结果；
  - `/status` 最终 `status=completed`；`done_tasks` 完整；总耗时记录（两片串行解析）；
  - Milvus：`parenting_docs` 新增/覆盖 `doc_id=儿童性格心理学` 1 条，`chunk_count` 等于 `parenting_chunks` 中 `file_title == "儿童性格心理学"` 的实际条数；全部 `chunk_id` 形如 `儿童性格心理学#{4位序号}`，序号从 `0000` 起连续无重复；切片 `part` 合法；
  - MinIO：`raw/{task_id}/儿童性格心理学.pdf` 存在；`images/儿童性格心理学/` 下对象数 = 合并后 `images/` 文件数；
  - 记录：整本耗时、分片耗时、chunk 总数、图片数（写入验收证据）。
- **风险提示**：若任一片轮询超过该片超时（按 §5.2 计算）而失败，属于验收失败，需记录并按 SPEC 排查（不得直接改成「通过」）。

### 用例 7（回归 / 真实）：不切分路径与邻接路径保持不变

- **前置**：虚拟机与 8000 服务，默认阈值（节选 6 页 ≤ 200）；逐项核对 `git diff --stat`。
- **输入**：上传 `doc/儿童性格心理学_节选.pdf`。
- **期望**：
  - 日志出现「无需切分」（`PDF 共 6 页 ≤ 单片上限 200，无需切分`），不出现「切分计划...片数=2」；不产生 `parts/` 目录；
  - `md_path` 仍为 `output/{yyyymmdd}/{task_id}/儿童性格心理学_节选/儿童性格心理学_节选.md`（与 M1 原路径一致）；`_new.md` 与 6 条切片、2 个 MinIO 对象与基线一致；
  - 上传一个普通 MD（可用 M1 已有测试 MD 或临时小 MD，验收后清理测试数据）走 `node_entry → node_md_img` 路径正常 `completed`，行为不变；
  - 静态核对：`state.py`、`main_graph.py`、`node_entry.py`、`node_md_img.py`、`node_document_split.py`、`node_metadata_extract.py`、`node_bge_embedding.py`、`node_import_milvus.py`、`api/file_import_service.py`、`page/import.html` 无改动（`git diff --name-only` 不包含）。

### 用例 8（异常 / 真实）：总页数超限与配置非法值

- **前置**：本地 `.venv`（不需 MinerU 调用）；8000 服务可选。
- **输入与期望**：
  - 纯函数：`normalize_split_limits(999, 2000) == (200, 2000)`；`normalize_split_limits(1, 1) == (1, 1)`。
  - 真实拦截：以 shell 环境变量 `PDF_MAX_TOTAL_PAGES=100` 启动服务（或独立进程调用 `node_pdf_to_md` 传 `doc/儿童性格心理学.pdf` 的 state），上传/执行 300 页 PDF → 抛 `ValueError`，错误文案含 `PDF 页数 300 超过上限 100`，任务 `failed`，**MinerU 未被调用**（日志无上传/轮询记录，且无 `parts/` 产物）。
  - 配置解析：独立子进程设置 `MINERU_MAX_PAGES_PER_PART=abc` / `=0` / `=999`（分别启动），打印 `mineru_config.max_pages_per_part` 经 `normalize_split_limits` 归一化后均为 `200`；`PDF_MAX_TOTAL_PAGES=abc` / `=0` → 归一化 `2000`。
- **验证方式**：`.venv` 子进程脚本，打印断言结果。

### 用例 9（规范 / 静态）：依赖、配置、代码卫生与改动范围

- **检查项**：
  - `pyproject.toml` 含 `pypdf`，`uv.lock` 已更新（`uv add pypdf` 成功）；
  - `.env.example` 含 `MINERU_MAX_PAGES_PER_PART=200`、`PDF_MAX_TOTAL_PAGES=2000` 及注释；`.env` 未被修改；
  - `python -m py_compile utils/pdf_split_utils.py common/config/mineru_config.py processor/import_processor/nodes/node_pdf_to_md.py` 通过；
  - 新增/修改的 `.py` 中无 `print(`；`node_pdf_to_md` 保留 `@node_log` 与 7 步 TODO；新增子步骤均为 `@step_log`；日志统一用 `common.logging.logger`；
  - `node_pdf_to_md.py` 中无硬编码 `200`/`2000`（页数上限来自 `mineru_config` + `normalize_split_limits`；允许 `PART_RETRY_*`、超时常量等非分页阈值常量存在）；
  - 不硬编码 IP / 集合名 / 模型路径；
  - `git status --short`：仅 `utils/pdf_split_utils.py`（新增）、`processor/import_processor/nodes/node_pdf_to_md.py`、`common/config/mineru_config.py`、`.env.example`、`pyproject.toml`、`uv.lock`、本 SPEC；无其他文件改动。

### 用例 10（真实 / 下游回归）：整书入库后 M2/M3 一致性

- **前置**：用例 6 已完成（`doc_id=儿童性格心理学` 已入库）；8001 服务已启动。
- **输入与期望**：
  - `GET /contents?keyword=儿童性格心理学` → 200，`items` 含 `doc_id=儿童性格心理学`；
  - `GET /contents/儿童性格心理学`（URL 编码）→ 200，`doc.chunk_count == len(chunks)`，`chunks` 按 `(part, chunk_id)` 升序且 `chunk_id` 序号连续，响应不含 `dense_vector`/`sparse_vector`/`file_title`；
  - `POST /query` 提问一个整书后段问题（如「蓝色性格的孩子有什么特点？」），`is_stream=false` → HTTP 200，`answer` 非空，`sources` 为列表，记录是否命中 `doc_id=儿童性格心理学`（命中记录即可，不硬性要求必须命中）；
  - `GET /health` → 200。
- **验证方式**：`requests` 脚本 + 记录响应摘要；8001 服务验完可停。

---

## 10. 待确认问题（已确认：Q1–Q10 + 2 项补充全部采用确认结论）

| # | 问题 | 确认结论 |
|---|---|---|
| Q1 | 触发条件与总页数保护 | 总页数 ≤ 单片上限 → 完全走原流程（不切分，行为不变）；`> 上限` → 切分；阈值默认 `MINERU_MAX_PAGES_PER_PART=200`（代码钳制 ≤ 200），可用小值（如 4）测试；总页数 `> PDF_MAX_TOTAL_PAGES=2000` → 直接失败并提示「PDF 页数 X 超过上限 Y，请手动拆分后再上传」 |
| Q2 | 切点算法 | 只在**顶层书签**起始页中找切点；在当前片 `(start, start+上限-1]` 内取最靠后的书签页作为下一片起点；无则硬切（`limit_end + 1`）；保证每片 ≤ 上限、全本不重叠不遗漏、不死循环；切点来源记 `outline`/`hard`/`end` |
| Q3 | 合并位置 | 全部在 `node_pdf_to_md` 内完成；输出仍是 `{local_dir}/{stem}/{stem}.md` + `{stem}/images/`；中间分片留在 `{stem}/parts/part_0X/…`（与 zip）便于排查；`state` 只写 `md_path`；`file_title`、raw 上传、下游节点均不变 |
| Q4 | Markdown 合并 | 按分片顺序各片 `strip()` 后用 `\n\n` 连接，不加人工标题/分隔符，不改内容 |
| Q5 | 图片合并 | 全部合并到 `{stem}/images/`；同名同内容（sha256 相同）只留一份（去重）；同名不同内容改名 `p{片序号}_{原文件名}` 并改写**该片** Markdown 中的图片引用；不留不存在引用的孤儿图（引用已同步改写） |
| Q6 | 重试与原子性 | 单片「上传/轮询/下载/解压」异常重试 1 次（间隔 2s）；仍失败抛 `RuntimeError("第 i/n 片 PDF 解析失败：…")`，任务 `failed`；因合并在入库前，失败不产生半截数据、不调下游节点 |
| Q7 | 进度与日志 | 不新增图节点、不改 `task_utils` 中文名（`done_tasks` 仍为「PDF转Markdown」）；每片解析/重试/合并/计划均有 info/warning 日志；禁止 `print` |
| Q8 | 依赖与配置 | `uv add pypdf`；`.env.example` 追加 `MINERU_MAX_PAGES_PER_PART=200`、`PDF_MAX_TOTAL_PAGES=2000`；不改 `.env`；其他配置、集合、依赖不动 |
| Q9 | 代码落点 | 切分/计划/合并的纯函数与文件操作放 `utils/pdf_split_utils.py`（便于单测）；`node_pdf_to_md.py` 只做编排、重试与日志；不改 `api/`、`page/`、`state.py`、`main_graph.py`、其他节点 |
| Q10 | 验收范围 | 按 §9 用例 1–10：本地用例（1/2/3/4/8/9）与真实用例（5/6/7/10）；用例 4 为 mock（写「部分验证（mock）」）；真实验收前虚拟机需开机；不新增测试依赖、不落地临时测试脚本；验收记录不得虚报 |

**补充确认（2 项，2026-12-29 审核通过）**：
1. **§3.5 轮询超时按片放宽（同意）**：`step_2_upload_and_poll` 增加可选参数 `timeout_seconds`（默认 600 不变），切分路径按片页数计算 `min(max(600, 页数*10), 3600)`，降低 194 页整片解析超时风险；单次解析路径不传参、行为不变。
2. **用例 1 保留 260 页 / `[10, 20]` → 3 片示例（同意）**：只验证 `plan_pdf_parts` 算法通用性（可切出 >2 片），实际导入不要求测。

**审核结论（2026-12-29）**：用户确认 Q1–Q10 全部采用默认结论及上述 2 项补充确认，本文档冻结为 v1.0，作为 Claude Code + DeepSeek 实现 M1A 的依据，按附录 A（实施指令）执行。实现完成后按 §9 与末尾「验收记录」表逐条回填，再更新 `docs/00-决策记录.md` 并沉淀 `dev-conventions` skill。

---

## 附录 A：给 Claude Code 的实施指令（可直接粘贴到 Claude Code）

> 使用前确认：项目在 `D:\Project\project_02\parenting_brain`；M1/M2/M3 已实现；`docs/03-SPEC-M1A-大PDF切分导入.md` 已审核冻结为 v1.0；虚拟机已开机（Milvus/MinIO/Mongo 可用）且 MinerU/VLM 配置可用。进入项目根后用 plan 模式先读文档再动手。

```text
请先阅读以下文档，再开始实现 M1A 大 PDF 切分导入：
1. .claude/skills/dev-conventions/SKILL.md（开发规范，必须遵守）
2. docs/03-SPEC-M1A-大PDF切分导入.md（本次实现依据，含文件清单/函数说明/伪代码/验收用例）
3. docs/03-SPEC-M1-内容导入链路.md（M1 现有行为基线，§3.3 node_pdf_to_md）
4. 现有代码：processor/import_processor/nodes/node_pdf_to_md.py、common/config/mineru_config.py、utils/task_utils.py、utils/path_util.py

本次只实现 M1A：新增 utils/pdf_split_utils.py；修改 common/config/mineru_config.py（新增 max_pages_per_part / max_total_pages，环境变量 MINERU_MAX_PAGES_PER_PART / PDF_MAX_TOTAL_PAGES）；修改 processor/import_processor/nodes/node_pdf_to_md.py（新增 step_2_plan_split / step_3_parse_and_merge / split_pdf_parts_step / parse_parts_step / merge_parts_step；step_2_upload_and_poll 增加可选 timeout_seconds；step_3_download_and_extract 泛化 extract_dir_obj 并复用 locate_markdown_file）；修改 .env.example 追加两个变量；执行 uv add pypdf 更新 pyproject.toml / uv.lock。
不改 api/、page/、processor/import_processor/state.py、main_graph.py、其他导入节点、M2/M3 文件、所有 docs 已审核文档（仅回填本 SPEC 的验收记录）、.claude/skills/；不改 .env；不新增图节点、不改 task_utils 中文名。
实现顺序：
1) common/config/mineru_config.py 新增配置字段与 _env_int 解析；
2) utils/pdf_split_utils.py 实现 normalize_split_limits / read_pdf_page_count / read_pdf_outline_pages / plan_pdf_parts / split_pdf_parts / locate_markdown_file / merge_part_outputs（纯本地、可单测）；
3) node_pdf_to_md.py 按 SPEC §3.7 / §8.5 重构（保留 @node_log + 7 步 TODO；新增子步骤 @step_log；禁止 print；日志用 common.logging.logger；常量按 §5.2；超时按片计算按 §3.5）；
4) .env.example 追加 MINERU_MAX_PAGES_PER_PART=200、PDF_MAX_TOTAL_PAGES=2000；
5) uv add pypdf；
6) 按 SPEC §9 验收用例逐条自测：本地用例 1/2/3/4/8/9 真实执行（用例 4 为 mock，写「部分验证（mock）」）；真实用例 5/6/7/10 需启动 8000（及 8001）服务、确保虚拟机与 MinerU 可用后执行，记录耗时、日志摘要、Milvus/MinIO 证据；把结果、证据摘要、日期回填到 docs/03-SPEC-M1A-大PDF切分导入.md 的「验收记录」表。
要求：
- 严格按 SPEC §3/§4/§5：切分计划、重试文案「第 i/n 片 PDF 解析失败：…」、总页数超限文案、合并摘要字段名必须一致；
- 页数上限/总页数上限不得硬编码 200/2000 在节点中（统一走 mineru_config + normalize_split_limits，代码钳制 <= 200）；
- 合并后 {stem}.md 与 {stem}/images/ 必须与单次解析路径同名同位置；{stem}/parts/ 不被下游节点读取；不得让下游节点感知切分；
- 失败向上抛，不吞异常、不降级为空文档；合并在入库前完成，任一分片失败不得产生半截数据；
- 验收记录不得虚报：没真实执行的写「待执行（未验证）」并注明原因，mock 验证写「部分验证（mock）」；
- 完成后运行 python -m py_compile 检查所有新增/修改的 .py 文件，列出新增/修改文件清单与验收结果；
- 不确定的地方先问我，不要擅自改 docs/ 已审核文档与 .claude/skills/。
```

---

## 验收记录（实现后回填）

> 回填规则：Claude Code 每跑完一条用例，把结果、证据摘要（日志/输出/查询结果/耗时）和日期填入下表；全部通过（或如实标注 mock/待执行）后，再更新 `docs/00-决策记录.md`（D22）并沉淀 `dev-conventions` skill。

| 用例 | 结果（通过/失败/待执行/部分验证） | 证据（日志/输出摘要） | 日期 |
|---|---|---|---|
| 用例 1 | 通过 | 8 组 `plan_pdf_parts` 结果与期望完全一致（含 300 页书签 `[(1,194),(195,300)]`、260 页 3 片），全量不变量通过；`total=0` / `max_pages=0` 均抛 `ValueError`。 | 2026-12-29 |
| 用例 2 | 通过 | `normalize_split_limits` 5 组输出为 `(200,2000)/(200,5000)/(4,2000)/(200,2000)/(200,2000)`；300 页整书页数=300、顶层书签=`[2,3,5,11,13,18,195]`；节选页数=6、`plan_pdf_parts(6, [], 4)=[(1,4),(5,6)]`。 | 2026-12-29 |
| 用例 3 | 通过 | 临时目录合并：摘要 `part_count=2、renamed_count=1、dedup_count=1、image_count=4、total_chars=71`；目标 images 为 `x.jpg/y.jpg/z.jpg/p02_x.jpg`；合并 MD 中 part_02 的 x 引用改为 `images/p02_x.jpg`、y 不变；无图片不创建 images；缺 MD 抛 `RuntimeError`。 | 2026-12-29 |
| 用例 4 | 部分验证（mock） | monkeypatch 上传/下载：首次失败第 2 次成功（upload 调用 2 次、download 1 次）；第 2/2 片两次失败抛 `RuntimeError("第 2/2 片 PDF 解析失败：MinerU 第二片异常")`；`node_pdf_to_md` 整体上抛、state 未写 `md_path`、`merge_parts_step` 未调用。 | 2026-12-29 |
| 用例 5 | 通过 | 任务 `be71b5c67cb14595`（`MINERU_MAX_PAGES_PER_PART=4`，总耗时 54.5s）：`completed`，done_tasks 含 8 项；日志计划 `总页数=6，单片上限=4，片数=2，计划=[(1,4),(5,6)]`、切点 `hard/end`；两片解析 15.0s/13.6s；合并 `片数=2，字符数=2523，图片数=2，重名改写=0，去重=0`；`parts/part_01.pdf`、`part_02.pdf` 及两片 MD 存在；Milvus 6 条 `#0000`–`#0005`、标题序列与基线逐项一致、docs `chunk_count=6`；MinIO 2 张图，`_new.md` 2 处链接为 MinIO 摘要图 URL。 | 2026-12-29 |
| 用例 6 | 通过 | 任务 `48c2d74f560b4757`，默认阈值，总耗时约 610.6s，`completed`；计划 `总页数=300，单片上限=200，片数=2，计划=[(1,194),(195,300)]`、切点 `outline/end`；两片解析 65.8s/32.7s；拆片 194/106 页；合并 `字符数=122332，图片数=20，重名改写=0，去重=0`；Milvus 289 条 `#0000`–`#0288` 连续无重复、docs `chunk_count=289`；MinIO raw 与 20 张图片齐全。 | 2026-12-29 |
| 用例 7 | 通过 | 默认阈值上传节选（任务 `4c3b9bf1fcd04556`，40.5s）：日志 `PDF 共 6 页 ≤ 单片上限 200，无需切分`，无 `parts/` 目录，`_new.md` 存在，Milvus 6 条/`docs` 不变，MinIO 2 张图；普通 MD `3f94207962bd4d91` 上传 6.1s 后 `completed`；`git diff --name-only` 确认受保护文件无改动。 | 2026-12-29 |
| 用例 8 | 通过 | `normalize_split_limits(999,2000)==(200,2000)`、`(1,1)==(1,1)`；子进程 `PDF_MAX_TOTAL_PAGES=100` 调 `step_2_plan_split(300 页)` 抛含 `PDF 页数 300 超过上限 100` 的 `ValueError`；子进程验证 `MINERU_MAX_PAGES_PER_PART=abc/0/999` 归一化均为 200、`PDF_MAX_TOTAL_PAGES=abc/0` 归一化均为 2000。 | 2026-12-29 |
| 用例 9 | 通过 | `pyproject.toml` 含 `pypdf>=7.4.2`、`uv.lock` 已含 pypdf；`.env.example` 含两个变量及注释；三个 `.py` `py_compile` 通过、无 `print(`；`node_pdf_to_md` 保留 `@node_log` + 7 步 TODO，新增子步骤均有 `@step_log`；节点无分页阈值硬编码（仅 HTTP 状态码 200）；改动范围仅为约定文件与本 SPEC。 | 2026-12-29 |
| 用例 10 | 通过 | `GET /contents?keyword=儿童性格心理学` → 200、total=2 且含 `doc_id=儿童性格心理学`；详情 → 200、`doc.chunk_count=289 == len(chunks)=289`，按 `(part, chunk_id)` 升序，chunk_id 集合完整覆盖 `#0000`–`#0288` 无缺失，响应不含 `dense_vector/sparse_vector/file_title`；`POST /query("蓝色性格的孩子有什么特点？", is_stream=false)` → 200、`intent=parenting_qa`、答案 771 字、sources=5 且命中 `儿童性格心理学`；`GET /health` → 200。 | 2026-12-29 |
