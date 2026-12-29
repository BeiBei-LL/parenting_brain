# SPEC - M3 内容浏览链路（v1.0 已审核冻结）

| 项 | 内容 |
|---|---|
| 模块编号 | M3 |
| 模块名称 | 内容浏览链路（只读内容浏览页 + 内容查询接口） |
| 文档版本 | v1.0（已审核冻结，2026-12-29） |
| 日期 | 2026-12-29 |
| 状态 | 已审核冻结（Q1–Q10 全部确认）→ 作为 Claude Code + DeepSeek 的实现依据；实现后回填验收结果 |
| 依赖 | M0 公共层、M1 已入库数据（`parenting_docs` / `parenting_chunks`）、M2 的 8001 服务 `api/query_service.py`、`docs/01-概要设计总纲.md` v1.0（§4.3）、`docs/02-数据对象设计.md` v1.0（§6.2 / §13.3） |
| 参考现有实现 | `parenting_brain` 的 `page/chat.html`（页面风格）、`api/query_service.py`（路由/异常风格）、`utils/clients/milvus_utils.py`、`common/constants/enums.py`；旧项目 `shopkeeper_brain` 无内容浏览页，本模块为新增 |
| 下一步 | 已审核冻结：阶段 4 交 Claude Code + DeepSeek 按附录 A 实现；之后可进入 M4 可选评估（Ragas） |

> 本文档与 `docs/02-数据对象设计.md` §13.3（内容浏览接口与 DTO）、§6.2（`parenting_docs` 字段）保持完全一致：字段名、响应结构、筛选语义均以数据对象设计为准，本文只做"落到文件与函数"的展开。
>
> 与初稿讨论稿的差异：**Q1 按用户要求改为「越界自动纠正」**——`page` / `page_size` 不返回 422，解析失败用默认值，数值越界钳制到边界（见 §3.1、§5.2、§10 Q1）。

---

## 1. 模块目标与边界

### 1.1 做什么（MVP 必须）

| # | 目标 | 验收口径（见 §9） |
|---|---|---|
| G1 | 8001 服务新增只读接口 `GET /contents`：文档摘要列表 + 筛选 + 排序 + 分页 | §5.2；用例 2/3/4 |
| G2 | 8001 服务新增只读接口 `GET /contents/{doc_id}`：文档元数据 + 按 `part` 排序的切片正文 | §5.3；用例 5/6 |
| G3 | 8001 服务新增 `GET /content.html`：返回只读内容浏览页 `page/content.html` | §5.1；用例 8 |
| G4 | 页面可按关键词/年龄段/问题类型/内容类型筛选、翻页、点击查看文档详情与切片正文 | §3.4；用例 9 |
| G5 | 所有内容接口只读、不返回向量字段（`dense_vector` / `sparse_vector`） | §5.5；用例 2/5/10 |

### 1.2 不做什么（划清边界）

- **不提供编辑 / 删除 / 重跑 / 上传 / 向量化入口**（D4 只读）；不改 `page/import.html`、`page/chat.html`。
- 不改 M1 导入模块（`processor/import_processor/`、`api/file_import_service.py`）与 M2 问答逻辑（`/query`、`/stream/{session_id}`、`/history/{session_id}`、`/chat.html`、`/health` 行为保持不变）。
- 不做文档级语义检索/向量搜索；`keyword` 仅按数据对象设计 Q5 做内存子串匹配。
- 不新增服务/端口（复用 8001）；不新增依赖（`pyproject.toml`、`uv.lock` 不变）；不新增/修改环境变量与 `.env` 键。
- 不引入前端框架、构建工具、CDN 资源。
- 不在接口里返回 `dense_vector` / `sparse_vector`；不暴露 `.env`、模型路径、API Key 等敏感配置。
- 不新增数据库表/集合；只读 `parenting_docs` 与 `parenting_chunks`。

### 1.3 上下游依赖图

```text
page/content.html（原生 HTML/CSS/JS）
   │ fetch GET /contents?page=&page_size=&age_group=&problem_type=&content_type=&keyword=
   │ fetch GET /contents/{encodeURIComponent(doc_id)}
   ▼
api/query_service.py  (8001，已有服务)
   │ 参数解析 / 内存筛选 / 排序 / 分页
   ▼
utils/clients/milvus_utils.py（新增 3 个只读查询函数）
   ├─ parenting_docs    （文档元数据，排除向量字段）
   └─ parenting_chunks  （按 file_title 查切片，按 part 排序，排除向量字段）
```

---

## 2. 核心流程

### 2.1 文档列表流程（`GET /contents`）

| # | 步骤 | 位置 | 说明 |
|---|---|---|---|
| 1 | 页面/调用方带 query 参数发起 GET | `page/content.html` / 测试脚本 | 参数全部为字符串；page/page_size 始终传数字；空筛选可不传 |
| 2 | 解析 `page` / `page_size` | `parse_bounded_int`（`api/query_service.py`） | 空/非整数用默认值；数值越界钳制，**不返回 422**（§3.1） |
| 3 | 读取全部文档元数据 | `milvus_utils.list_doc_metadata()` | 只取 `DOC_LIST_OUTPUT_FIELDS`，不取向量；异常记日志并抛 `RuntimeError` |
| 4 | 内存筛选 | `filter_docs` | 年龄段/问题类型具体值并入「通用」；内容类型精确；keyword 四字段不区分大小写；非法枚举 → 空结果（§3.2） |
| 5 | 排序 → 分页 → 组装 | `sort_docs` → `paginate_items` → `build_doc_summary` | `doc_id` 升序稳定排序；分页返回当前页 + `total`（§3.3） |
| 6 | 返回 JSON | `content_list` 路由 | `{"total", "page", "page_size", "items"}`；异常 → 500（§5.2） |

### 2.2 文档详情流程（`GET /contents/{doc_id}`）

| # | 步骤 | 位置 | 说明 |
|---|---|---|---|
| 1 | 带 `doc_id`（= `file_title`）发起 GET | 页面/测试脚本 | 中文与特殊字符前端 `encodeURIComponent` |
| 2 | 查文档元数据 | `milvus_utils.get_doc_metadata(doc_id)` | `doc_id == "{转义}"`，返回 1 条或 `None` |
| 3 | 不存在 → 404 | `content_detail` 路由 | `{"error": "文档不存在"}`（不查 chunks） |
| 4 | 查该文档切片 | `milvus_utils.list_doc_chunks(doc_id)` | `file_title == "{转义}"`，只取 `DOC_CHUNK_OUTPUT_FIELDS` |
| 5 | 组装 doc + chunks | `build_doc_detail` / `build_chunk_items` | doc 11 字段；chunks 5 字段，按 `(part, chunk_id)` 升序（§3.3） |
| 6 | 返回 JSON | `content_detail` 路由 | `{"doc": {...}, "chunks": [...]}`；异常 → 500（§5.3） |

### 2.3 页面交互流程（`content.html`）

1. 打开页面 → `loadList()`：请求 `GET /contents?page=1&page_size=20`，渲染左侧文档卡片、分页条；右栏显示初始提示「请选择左侧文档查看详情」。
2. 输入关键词 / 选择下拉 → 点「查询」或搜索框回车 → `state.page=1` → `loadList()`；请求参数只带非空筛选值（`URLSearchParams`）；结果为空显示空态提示。
3. 点击某张文档卡片 → `loadDetail(doc_id)`：`fetch("/contents/" + encodeURIComponent(doc_id))` → 右栏渲染标题、标签、元数据、切片正文；卡片高亮；不跳转新页面。
4. 点击「下一页」/「上一页」→ 修改 `state.page` → `loadList()`；在首页/末页对应按钮禁用。
5. 点击「重置」→ 清空关键词与三个下拉 → `state.page=1` → 重新 `loadList()` → 右栏恢复初始提示。
6. 接口报错（4xx/5xx 或网络失败）→ 列表区或详情区显示错误文案（`error` 字段或"加载失败，请稍后重试"），不弹窗、不白屏。

---

## 3. 核心处理逻辑

### 3.1 参数解析：`parse_bounded_int(raw, default, low, high=None) -> int`

规则（Q1，**越界自动纠正、不报 422**）：

1. `raw` 为 `None`、空串、纯空格、或 `int(text)` 失败（如 `"abc"`、`"1.5"`）→ 返回 `default`。
2. 解析为整数后 `< low` → 返回 `low`。
3. 若 `high is not None` 且 `> high` → 返回 `high`。
4. 否则返回该整数。

调用：
- `page = parse_bounded_int(page, 1, 1, None)`；`page_size = parse_bounded_int(page_size, DEFAULT_PAGE_SIZE, 1, MAX_PAGE_SIZE)`（`DEFAULT_PAGE_SIZE=20`，`MAX_PAGE_SIZE=100`）。
- 路由参数声明为 `str | None = None`（**不用 `int` 注解 + `Query(ge/le)`**，避免 FastAPI 自动返回 422）。

示例：

| raw（page） | 结果 | raw（page_size） | 结果 |
|---|---|---|---|
| 不传 / `""` / `"abc"` | 1 | 不传 / `""` / `"abc"` | 20 |
| `"0"` / `"-3"` | 1 | `"0"` / `"-5"` | 1 |
| `"2"` | 2 | `"500"` | 100 |
| — | — | `"10"` | 10 |

> `page` 大于总页数**不报错、不自动改页码**：正常返回 200，`page` 原样回显，`items=[]`，`total` 为真实总数（分页边界由前端按钮禁用兜底）。

### 3.2 内存筛选：`filter_docs(docs, age_group, problem_type, content_type, keyword) -> list[dict]`

1. 清洗：每个筛选值 `strip()` 后为空串 → 视为未传（`None`）；`keyword` 同样去首尾空格。
2. 枚举校验（**非法枚举不报 422、不猜映射，直接返回空结果 `[]`**）：
   - `age_group` 非空且不在 `AGE_GROUPS`（`common/constants/enums.py`）→ 返回 `[]`；
   - `problem_type` 非空且不在 `PROBLEM_TYPES` → 返回 `[]`；
   - `content_type` 非空且不在 `CONTENT_TYPES` → 返回 `[]`。
3. 过滤规则（逐条 doc 判断，全部满足才保留）：
   - `age_group`：`expand_filter_value(age_group)` 得允许集合（具体值 → `[值, "通用"]`；`"通用"`/`"其他"` → `[自身]`），doc 的 `age_group` ∈ 允许集合；
   - `problem_type`：同年龄段的并入「通用」规则；
   - `content_type`：精确相等；
   - `keyword`：`kw = keyword.lower()`，在 `DOC_KEYWORD_FIELDS = ("article_title", "scenario", "author", "source_file")` 任取一字段 `str(doc.get(field) or "").lower()` 包含 `kw` 即命中。
4. 返回保留下来的原始 doc 列表（顺序不保证，由 `sort_docs` 统一排序）。

### 3.3 排序、分页、组装

- `sort_docs(docs) -> list[dict]`：按 `str(doc.get("doc_id") or "")` 升序（Python 默认字符串比较，分页稳定）。
- `paginate_items(items, page, page_size) -> tuple[list[dict], int]`：
  - `total = len(items)`；`start = (page - 1) * page_size`；
  - 返回 `(items[start : start + page_size], total)`（`start` 超出时返回 `[]`，`total` 不变）。
- `build_doc_summary(doc) -> dict`：严格取 10 个字段，缺省 `""`，`chunk_count` 转 `int` 缺省 0（字段表见 §4.1）。
- `build_doc_detail(doc) -> dict`：严格取 11 个字段（列表 10 个 + `source_url`，见 §4.2）。
- `build_chunk_items(chunks) -> list[dict]`：
  - 每个 chunk 仅取 5 字段：`chunk_id`/`title`/`parent_title`/`content` 缺省 `""`，`part` 转 `int` 缺省 0；
  - 排序键 `(int(part), str(chunk_id))` 升序（数据对象：按 `part` 排序；`chunk_id` 兜底保证稳定）。

### 3.4 页面逻辑要点（`page/content.html`）

- 固定常驻 `state = { page: 1, pageSize: 20, total: 0, keyword: "", ageGroup: "", problemType: "", contentType: "", currentDocId: null }`。
- 下拉选项静态写死，与 `common/constants/enums.py` 保持一致：
  - 年龄段：`全部` + `0-3岁 / 3-6岁 / 6-12岁 / 12+岁 / 通用 / 其他`
  - 问题类型：`全部` + `情绪管理 / 行为引导 / 学习能力 / 社交能力 / 亲子沟通 / 通用 / 其他`
  - 内容类型：`全部` + `育儿建议 / 专家文章 / 亲子案例 / 沟通话术 / 知识科普 / 其他`
  - `"全部"` 对应空值，不加入请求参数。
- 请求 URL 用 `URLSearchParams` 拼：始终带 `page`、`page_size`；筛选值非空才带。
- 渲染：文档卡片/详情/切片**只用 DOM API + `textContent` 写入接口数据**；不使用 `innerHTML` 拼接任何接口数据（防 XSS）。
- 详情元数据：展示 `article_title`、`doc_id`、`author`、`content_type`、`age_group`、`problem_type`、`scenario`、`source_file`、`source_path`、`source_url`、`chunk_count`（空值显示 `—`）。
- 切片渲染：每条显示 `title`、`chunk_id`、`parent_title`、`part` 与正文 `content`（CSS `white-space: pre-wrap`，纯文本，不渲染 Markdown）。
- 分页文案：`第 {page} / {totalPages} 页，共 {total} 条`，`totalPages = Math.max(1, Math.ceil(total / pageSize))`；`page<=1` 禁用上一页，`page>=totalPages` 禁用下一页。
- 页面不出现任何编辑、删除、重跑、上传按钮或链接。

---

## 4. 数据结构

### 4.1 `ContentListItem`（`items[]` 单项，10 字段）

| 字段 | 类型 | 来源 | 说明 |
|---|---|---|---|
| `doc_id` | str | `parenting_docs.doc_id` | 主键 = `file_title` |
| `article_title` | str | 同名字段 | 文档标题 |
| `author` | str | 同名字段 | 作者 |
| `content_type` | str | 同名字段 | 内容类型枚举 |
| `age_group` | str | 同名字段 | 年龄段枚举 |
| `problem_type` | str | 同名字段 | 问题类型枚举 |
| `scenario` | str | 同名字段 | 场景描述 |
| `source_file` | str | 同名字段 | 原文件名 |
| `source_path` | str | 同名字段 | 来源路径（MinIO 对象路径） |
| `chunk_count` | int | 同名字段 | 切片数量 |

> 列表项**不含** `source_url`、`file_title`、`dense_vector`、`sparse_vector`。

### 4.2 `ContentDetailDoc`（`doc`，11 字段）

`ContentListItem` 的 10 个字段 + `source_url`（str，资源链接，缺省 `""`）。顺序：`doc_id, article_title, author, content_type, age_group, problem_type, scenario, source_file, source_path, source_url, chunk_count`。

### 4.3 `ContentChunk`（`chunks[]` 单项，5 字段）

| 字段 | 类型 | 说明 |
|---|---|---|
| `chunk_id` | str | 形如 `{file_title}#{seq:04d}` |
| `title` | str | 当前小节标题 |
| `parent_title` | str | 上级标题 |
| `part` | int | 同一小节内第几片（从 1 开始；排序键） |
| `content` | str | 切片正文 |

### 4.4 响应 JSON 示例（与数据对象设计 §13.3 一致）

```json
// ContentListResponse
{
  "total": 12,
  "page": 1,
  "page_size": 20,
  "items": [
    {
      "doc_id": "儿童情绪管理指南",
      "article_title": "3-6岁孩子发脾气时，家长可以这样做",
      "author": "未知",
      "content_type": "育儿建议",
      "age_group": "3-6岁",
      "problem_type": "情绪管理",
      "scenario": "孩子一不顺心就哭闹打滚，家长不知如何安抚",
      "source_file": "儿童情绪管理指南.pdf",
      "source_path": "raw/9f1c.../儿童情绪管理指南.pdf",
      "chunk_count": 8
    }
  ]
}
```

```json
// ContentDetailResponse
{
  "doc": {
    "doc_id": "儿童情绪管理指南",
    "article_title": "3-6岁孩子发脾气时，家长可以这样做",
    "author": "未知",
    "content_type": "育儿建议",
    "age_group": "3-6岁",
    "problem_type": "情绪管理",
    "scenario": "孩子一不顺心就哭闹打滚，家长不知如何安抚",
    "source_file": "儿童情绪管理指南.pdf",
    "source_path": "raw/9f1c.../儿童情绪管理指南.pdf",
    "source_url": "",
    "chunk_count": 8
  },
  "chunks": [
    {
      "chunk_id": "儿童情绪管理指南#0000",
      "title": "一、为什么孩子会发脾气",
      "parent_title": "儿童情绪管理指南",
      "part": 1,
      "content": "……"
    }
  ]
}
```

### 4.5 Milvus 只读字段清单（`common/constants/content_constants.py` 新增）

| 常量 | 值 | 用途 |
|---|---|---|
| `DOC_LIST_OUTPUT_FIELDS` | `("doc_id","article_title","author","content_type","age_group","problem_type","scenario","source_file","source_path","chunk_count")` | 列表查询字段（也用于详情 doc 的主体） |
| `DOC_DETAIL_OUTPUT_FIELDS` | `DOC_LIST_OUTPUT_FIELDS + ("source_url",)` | 详情 `get_doc_metadata` 输出字段 |
| `DOC_CHUNK_OUTPUT_FIELDS` | `("chunk_id","title","parent_title","part","content")` | 切片查询字段（不含向量） |
| `DOC_KEYWORD_FIELDS` | `("article_title","scenario","author","source_file")` | keyword 匹配字段 |
| `DOC_QUERY_LIMIT` | `16384` | 单次 `query` 上限（MVP 文档量小；超出不在 M3 处理） |
| `DEFAULT_PAGE_SIZE` | `20` | 默认每页条数 |
| `MAX_PAGE_SIZE` | `100` | 每页条数上限（越界钳制到 100） |

### 4.6 页面前端状态对象（`page/content.html` 内）

| 键 | 类型 | 初始值 | 说明 |
|---|---|---|---|
| `page` | number | `1` | 当前页码 |
| `pageSize` | number | `20` | 固定 20 |
| `total` | number | `0` | 最近一次列表响应的 total |
| `keyword` | string | `""` | 搜索关键词 |
| `ageGroup` | string | `""` | 空 = 全部 |
| `problemType` | string | `""` | 空 = 全部 |
| `contentType` | string | `""` | 空 = 全部 |
| `currentDocId` | string \| null | `null` | 当前右侧展示的文档 |

---

## 5. 接口设计

> 所有接口均为 **GET（只读）**，挂在现有 8001 服务 `api/query_service.py`；错误响应统一 `{"error": "..."}`（与 M2 一致）。

### 5.1 `GET /content.html`

- 处理：`FileResponse(PROJECT_ROOT / "page" / "content.html", media_type="text/html")`；文件不存在 → 500 `{"error": "content.html 不存在"}`（与 `/chat.html` 同写法）。
- 响应：200，`text/html; charset=utf-8`。

### 5.2 `GET /contents`

| Query 参数 | 类型（声明） | 默认 | 规则 |
|---|---|---|---|
| `page` | `str \| None` | `"1"`（解析后） | 不传/空/非整数 → 1；`<1` → 1；无上限；`>总页数` → 200 且 `items=[]` |
| `page_size` | `str \| None` | `"20"` | 不传/空/非整数 → 20；`<1` → 1；`>100` → 100 |
| `age_group` | `str \| None` | 无 | 空串/纯空格 = 不过滤；具体枚举值并入「通用」；`通用`/`其他` 不扩展；非枚举值 → 空结果 |
| `problem_type` | `str \| None` | 无 | 同上 |
| `content_type` | `str \| None` | 无 | 空串 = 不过滤；按枚举精确匹配；非枚举值 → 空结果 |
| `keyword` | `str \| None` | 无 | 去首尾空格后为空 = 不过滤；否则在 `article_title`/`scenario`/`author`/`source_file` 上不区分大小写子串匹配 |

- **成功 200**：`ContentListResponse`（§4.4）：
  - `total`：筛选后、分页前的文档总数（int）；
  - `page` / `page_size`：**纠正后的实际生效值**（回显）；
  - `items`：当前页 `ContentListItem` 数组（每项严格 10 字段）。
- **异常**：
  - 无 422（参数全部手动解析，越界自动纠正，见 §3.1）；
  - Milvus 查询异常 → 500 `{"error": "查询文档列表失败"}`，服务端记 `logger.error(..., exc_info=True)`，不把堆栈/路径返回给前端。
- 参数纠正示例：

| 请求 | 实际生效 |
|---|---|
| `GET /contents` | `page=1, page_size=20` |
| `GET /contents?page=2&page_size=10` | `page=2, page_size=10` |
| `GET /contents?page=0&page_size=500` | `page=1, page_size=100` |
| `GET /contents?page=abc&page_size=xyz` | `page=1, page_size=20` |
| `GET /contents?page=999` | `page=999, items=[], total=<真实总数>` |
| `GET /contents?age_group=&keyword=%20%20` | 两个筛选均视为未传 |

### 5.3 `GET /contents/{doc_id}`

- 路径参数：`doc_id`（= `file_title`，中文/空格/`#`/`%` 等由前端 `encodeURIComponent`，FastAPI 自动 URL 解码成字符串；类型 `str`）。文件名不含 `/`，故用普通路径参数 `{doc_id}`，不用 `{doc_id:path}`。
- **成功 200**：`ContentDetailResponse`（§4.4）：`{"doc": ContentDetailDoc, "chunks": ContentChunk[]}`；`chunks` 按 `(part, chunk_id)` 升序。
- **404**：`get_doc_metadata` 无结果 → `{"error": "文档不存在"}`。
- **500**：Milvus 查询异常 → `{"error": "查询文档详情失败"}`（服务端记日志）。
- 说明：若 `chunks` 为空（数据异常），仍返回 200：`doc.chunk_count` 按库中值、`chunks=[]`（本模块不修数据）。

### 5.4 错误响应格式

```json
{"error": "文档不存在"}
```

- 404 用于不存在的 `doc_id`；500 用于 Milvus 读取失败；文案固定为上述三句，不返回异常堆栈。

### 5.5 只读约束

- 仅注册 GET 路由；`POST /contents` 等由 FastAPI 自动返回 405，不新增写入接口。
- 列表与详情响应中不得出现 `dense_vector`、`sparse_vector`、`file_title`（列表/详情 doc 均按字段白名单组装，不直接透传 Milvus 行）。

---

## 6. 程序文件清单

| # | 文件 | 操作 | 职责 |
|---|---|---|---|
| 1 | `common/constants/content_constants.py` | **新增** | 内容浏览常量：字段白名单元组、分页默认/上限、查询 limit、keyword 字段（§4.5） |
| 2 | `utils/clients/milvus_utils.py` | **修改** | 新增 3 个只读查询函数：`list_doc_metadata` / `get_doc_metadata` / `list_doc_chunks`（复用 `get_milvus_client()`、`escape_milvus_string`、`milvus_config`）；不改已有函数行为 |
| 3 | `api/query_service.py` | **修改** | 顶部 import 常量与 3 个查询函数；新增 `parse_bounded_int` / `filter_docs` / `sort_docs` / `paginate_items` / `build_doc_summary` / `build_doc_detail` / `build_chunk_items` 纯函数；新增 3 个 GET 路由 `content_html` / `content_list` / `content_detail`；不改已有路由与 `sys.path` 头部 |
| 4 | `page/content.html` | **新增** | 只读内容浏览页：筛选栏 + 左列表 + 右详情 + 分页（原生 HTML/CSS/JS，内联样式与脚本） |
| 5 | `docs/03-SPEC-M3-内容浏览链路.md` | 本文档 | 设计依据；实现后回填验收记录 |

**不修改**：`pyproject.toml`、`uv.lock`、`.env`、`.env.example`、`page/chat.html`、`page/import.html`、`api/file_import_service.py`、`processor/import_processor/`、`processor/query_processor/`、`common/config/`、`common/prompt/`、`.claude/skills/`（验收沉淀阶段再统一更新）。

---

## 7. 函数说明

### 7.1 `utils/clients/milvus_utils.py`（新增）

| 函数 | 入参 | 出参 | 异常 | 说明 |
|---|---|---|---|---|
| `list_doc_metadata()` | 无 | `list[dict]` | `RuntimeError`（契约，供接口层转 500） | `client.query(collection_name=milvus_config.docs_collection, filter='doc_id != ""', output_fields=list(DOC_LIST_OUTPUT_FIELDS), limit=DOC_QUERY_LIMIT)`；异常 `logger.opt(exception=True).error(...)` 后 `raise RuntimeError("查询文档元数据失败：...")` |
| `get_doc_metadata(doc_id)` | `doc_id: str` | `dict \| None` | 同上 | `doc_id.strip()` 为空直接返回 `None`；`filter=f'doc_id == "{escape_milvus_string(doc_id)}"'`，`output_fields=list(DOC_DETAIL_OUTPUT_FIELDS)`，`limit=1`；空结果返回 `None` |
| `list_doc_chunks(doc_id)` | `doc_id: str` | `list[dict]` | 同上 | `filter=f'file_title == "{escape_milvus_string(doc_id)}"'`，`output_fields=list(DOC_CHUNK_OUTPUT_FIELDS)`，`limit=DOC_QUERY_LIMIT`；空结果返回 `[]` |

- 三个函数均通过 `get_milvus_client()` 取懒加载单例；集合名读 `milvus_config.docs_collection` / `milvus_config.chunks_collection`，不硬编码。
- 排序不在工具层做（列表在 `sort_docs`、切片在 `build_chunk_items`），工具层只负责读取与字段裁剪。

### 7.2 `api/query_service.py`（新增）

| 函数 | 入参 | 出参 | 异常/错误 | 调用关系 |
|---|---|---|---|---|
| `parse_bounded_int(raw, default, low, high=None)` | `raw: str \| None`，`default/low: int`，`high: int \| None` | `int` | 不抛异常 | 被 `content_list` 调用；纯函数可单测 |
| `filter_docs(docs, age_group=None, problem_type=None, content_type=None, keyword=None)` | `docs: list[dict]`，筛选值 `str \| None` | `list[dict]` | 不抛异常 | 被 `content_list` 调用；依赖 `AGE_GROUPS/PROBLEM_TYPES/CONTENT_TYPES/expand_filter_value`、`DOC_KEYWORD_FIELDS` |
| `sort_docs(docs)` | `list[dict]` | `list[dict]`（新列表） | 不抛 | 被 `content_list` 调用 |
| `paginate_items(items, page, page_size)` | `items: list`，`page/page_size: int` | `tuple[list, int]` | 不抛 | 被 `content_list` 调用 |
| `build_doc_summary(doc)` | `dict` | `dict`（10 字段） | 不抛 | 被 `content_list` 调用 |
| `build_doc_detail(doc)` | `dict` | `dict`（11 字段） | 不抛 | 被 `content_detail` 调用 |
| `build_chunk_items(chunks)` | `list[dict]` | `list[dict]`（5 字段，已排序） | 不抛 | 被 `content_detail` 调用 |
| `content_html()`（路由 `GET /content.html`） | 无 | `FileResponse` 或 500 `JSONResponse` | — | 同 `/chat.html` 写法 |
| `content_list(...)`（路由 `GET /contents`） | `page, page_size, age_group, problem_type, content_type, keyword`，均为 `str \| None = None` | `dict` 或 500 `JSONResponse` | 捕获 `Exception` → 500 | 调 `parse_bounded_int` → `list_doc_metadata` → `filter_docs` → `sort_docs` → `paginate_items` → `build_doc_summary` |
| `content_detail(doc_id)`（路由 `GET /contents/{doc_id}`） | `doc_id: str` | `dict` 或 404/500 `JSONResponse` | `doc_id` 不存在 → 404；查询异常 → 500 | 调 `get_doc_metadata` → `list_doc_chunks` → `build_doc_detail` / `build_chunk_items` |

### 7.3 `page/content.html`（新增页面脚本函数）

| 函数 | 说明 |
|---|---|
| `buildQuery()` | 由 `state` 生成 `/contents?...` 查询串（`URLSearchParams`：page/page_size + 非空筛选） |
| `loadList()` | 请求列表 → 成功 `renderList(data)`，失败列表区显示错误文案；管理加载中状态 |
| `renderList(data)` | 更新 `state.total`；`#docList` 清空后用 `createElement` + `textContent` 逐条渲染卡片；空结果渲染空态；调用 `renderPagination()` |
| `renderDocCard(item)` | 单张卡片：`article_title`、`content_type`/`age_group`/`problem_type` 标签、`scenario`、作者/来源/切片数；点击触发 `loadDetail(item.doc_id)` |
| `loadDetail(docId)` | `fetch("/contents/" + encodeURIComponent(docId))` → 成功 `renderDetail(data)`；失败详情区显示错误文案 |
| `renderDetail(data)` | 右栏渲染文档标题、标签、元数据、切片列表（`title` / `chunk_id` / `parent_title` / `part` / `content`，正文 `pre-wrap`） |
| `renderPagination()` | 计算 `totalPages`；更新 `#pageInfo`、`#prevBtn`/`#nextBtn` 禁用状态 |
| `resetFilters()` | 清空输入框/下拉，`state.page=1`，右栏恢复初始提示，`loadList()` |

页面固定元素 id：`keywordInput`、`ageGroupSelect`、`problemTypeSelect`、`contentTypeSelect`、`searchBtn`、`resetBtn`、`listStatus`、`docList`、`prevBtn`、`nextBtn`、`pageInfo`、`detailPanel`、`detailEmpty`、`detailBody`、`detailTitle`、`detailTags`、`detailMeta`、`chunkList`。

---

## 8. 伪代码

### 8.1 `parse_bounded_int`

```text
FUNCTION parse_bounded_int(raw, default, low, high=None):
    IF raw is None: RETURN default
    text = str(raw).strip()
    IF text == "": RETURN default
    TRY: value = int(text)
    EXCEPT: RETURN default
    IF value < low: RETURN low
    IF high is not None AND value > high: RETURN high
    RETURN value
```

### 8.2 `filter_docs`

```text
FUNCTION filter_docs(docs, age_group=None, problem_type=None, content_type=None, keyword=None):
    ag = clean(age_group); pt = clean(problem_type); ct = clean(content_type); kw = clean(keyword)
    IF ag is not None AND ag NOT IN AGE_GROUPS: RETURN []
    IF pt is not None AND pt NOT IN PROBLEM_TYPES: RETURN []
    IF ct is not None AND ct NOT IN CONTENT_TYPES: RETURN []
    ag_allowed = expand_filter_value(ag) IF ag is not None ELSE None
    pt_allowed = expand_filter_value(pt) IF pt is not None ELSE None
    kw_lower = kw.lower() IF kw is not None ELSE None
    result = []
    FOR doc IN docs:
        IF ag_allowed is not None AND str(doc.get("age_group") or "") NOT IN ag_allowed: CONTINUE
        IF pt_allowed is not None AND str(doc.get("problem_type") or "") NOT IN pt_allowed: CONTINUE
        IF ct is not None AND str(doc.get("content_type") or "") != ct: CONTINUE
        IF kw_lower is not None:
            hit = ANY(kw_lower IN str(doc.get(f) or "").lower() FOR f IN DOC_KEYWORD_FIELDS)
            IF NOT hit: CONTINUE
        result.append(doc)
    RETURN result
```

### 8.3 `content_list` 路由

```text
ROUTE GET /contents:
    page_val = parse_bounded_int(page, 1, 1, None)
    size_val = parse_bounded_int(page_size, DEFAULT_PAGE_SIZE, 1, MAX_PAGE_SIZE)
    TRY:
        docs = list_doc_metadata()
        filtered = filter_docs(docs, age_group, problem_type, content_type, keyword)
        ordered = sort_docs(filtered)
        page_docs, total = paginate_items(ordered, page_val, size_val)
        items = [build_doc_summary(d) FOR d IN page_docs]
        RETURN {"total": total, "page": page_val, "page_size": size_val, "items": items}
    EXCEPT Exception AS exc:
        logger.error("查询内容列表失败：...", exc_info=True)
        RETURN JSONResponse(500, {"error": "查询文档列表失败"})
```

### 8.4 `content_detail` 路由

```text
ROUTE GET /contents/{doc_id}:
    TRY:
        row = get_doc_metadata(doc_id)
        IF NOT row: RETURN JSONResponse(404, {"error": "文档不存在"})
        raw_chunks = list_doc_chunks(doc_id)
    EXCEPT Exception AS exc:
        logger.error("查询内容详情失败：...", exc_info=True)
        RETURN JSONResponse(500, {"error": "查询文档详情失败"})
    RETURN {"doc": build_doc_detail(row), "chunks": build_chunk_items(raw_chunks)}
```

### 8.5 `build_chunk_items`

```text
FUNCTION build_chunk_items(chunks):
    items = []
    FOR c IN chunks:
        items.append({
            "chunk_id": str(c.get("chunk_id") or ""),
            "title": str(c.get("title") or ""),
            "parent_title": str(c.get("parent_title") or ""),
            "part": int(c.get("part") or 0),
            "content": str(c.get("content") or ""),
        })
    items.sort(key=lambda x: (x["part"], x["chunk_id"]))
    RETURN items
```

---

## 9. 验收用例

**前置条件（全部用例共用）**

1. 依赖：不新增依赖；测试脚本用项目 `.venv` 的 Python（`requests` 已可用）。
2. 外部服务：**虚拟机已开机**（`192.168.74.129`），Milvus 19530 可连；`parenting_docs` 至少有 1 条文档、`parenting_chunks` 有对应切片（M1 已入库，例如 `孩子发脾气时的家庭应对方法` 9 条切片）。
3. 启动服务（项目根目录，8001）：
   ```powershell
   uv run .venv/Scripts/python.exe api/query_service.py
   ```
   预期日志：`Uvicorn running on http://127.0.0.1:8001`。
4. Windows 中文参数/路径一律用 Python `requests`（`params=` 自动 URL 编码，路径用 `urllib.parse.quote(doc_id, safe="")`），不要用 `curl` 手拼中文；浏览器直接打开 `http://127.0.0.1:8001/content.html`。
5. 本模块只读，不写入 Milvus；测试不会改动任何文档数据。

**用例 1（单元：参数纠正 + 筛选语义）**

- 操作（项目根）：
  ```powershell
  uv run .venv/Scripts/python.exe -c "from api.query_service import parse_bounded_int, filter_docs; print([parse_bounded_int(x,1,1) for x in [None,'','abc','0','-3','2']]); print([parse_bounded_int(x,20,1,100) for x in [None,'abc','0','-5','500','10']]); docs=[{'doc_id':'a','age_group':'3-6岁','problem_type':'情绪管理','content_type':'育儿建议','article_title':'孩子发脾气','scenario':'哭闹','author':'未知','source_file':'a.pdf'},{'doc_id':'b','age_group':'通用','problem_type':'通用','content_type':'亲子案例','article_title':'沟通','scenario':'对话','author':'张三','source_file':'B.PDF'},{'doc_id':'c','age_group':'0-3岁','problem_type':'行为引导','content_type':'知识科普','article_title':'睡眠','scenario':'夜醒','author':'未知','source_file':'c.pdf'}]; print([d['doc_id'] for d in filter_docs(docs, age_group='3-6岁')]); print([d['doc_id'] for d in filter_docs(docs, age_group='通用')]); print([d['doc_id'] for d in filter_docs(docs, age_group='乱写')]); print([d['doc_id'] for d in filter_docs(docs, content_type='亲子案例')]); print([d['doc_id'] for d in filter_docs(docs, keyword='b.pdf')]); print([d['doc_id'] for d in filter_docs(docs, keyword='   ')])"
  ```
- 期望输出依次：
  - `[1, 1, 1, 1, 1, 2]`
  - `[20, 20, 1, 1, 100, 10]`
  - `['a', 'b']`（3-6岁 + 通用）
  - `['b']`（通用不扩展）
  - `[]`（非法枚举 → 空结果，不抛错）
  - `['b']`（content_type 精确）
  - `['b']`（keyword 大小写不敏感、匹配 source_file）
  - `['a', 'b', 'c']`（空白 keyword 不过滤）

**用例 2（正常：列表默认分页 + 字段白名单）**

- 操作：`requests.get('http://127.0.0.1:8001/contents', timeout=30)`。
- 期望：HTTP 200；响应键为 `{total, page, page_size, items}`；`page==1`、`page_size==20`；`total==len(list_doc_metadata())` 同口径（`total >= len(items)`，`len(items) <= 20`）；每条 `item` 键**恰好**为 §4.1 的 10 个字段；原始响应文本不含 `dense_vector`、`sparse_vector`、`file_title`。

**用例 3（正常 + 边界：分页与越界自动纠正）**

- 操作（对 `/contents` 依次请求）：
  1. `page_size=2` → `len(items) <= 2`，`total` 与默认请求一致；
  2. `page=2&page_size=2` → 若 `total>2`，其首条 `doc_id` 与第 1 页首条不同；
  3. `page=999` → HTTP 200，`page==999`、`items==[]`、`total` 不变；
  4. `page=0` → HTTP 200，响应 `page==1`；
  5. `page=abc&page_size=xyz` → HTTP 200，`page==1`、`page_size==20`；
  6. `page_size=500` → HTTP 200，`page_size==100`；
  7. `page_size=0` → HTTP 200，`page_size==1`、`len(items) <= 1`；
  8. 以上均**不是 422**。
- 期望：全部 200；数值符合「§3.1 示例表」。

**用例 4（正常：筛选 + keyword + 非法枚举）**

- 操作（`requests.get('http://127.0.0.1:8001/contents', params=..., timeout=30)`）：
  - `age_group=3-6岁` → 200；`items` 每条 `age_group ∈ {"3-6岁","通用"}`；
  - `age_group=通用` → 200；每条 `age_group == "通用"`；
  - `content_type=育儿建议` → 200；每条 `content_type == "育儿建议"`；
  - `keyword=发脾气` → 200；每条在 `article_title/scenario/author/source_file` 任一字段（不区分大小写）包含 `发脾气`；
  - `keyword=zzz_不存在` → 200；`total==0`、`items==[]`；
  - `age_group=乱写` 与 `problem_type=乱写` → 200；`total==0`、`items==[]`（不是 422）；
  - `age_group=&problem_type=&content_type=&keyword=%20` → 等同无筛选（`total` 与用例 2 一致）。
- 期望：全部 200；断言条件全部成立；并记录实际命中的 `total`（例如 `age_group=3-6岁` 的条数）。

**用例 5（正常：详情 + 切片排序 + 无向量）**

- 操作：先取用例 2 的 `items[0]["doc_id"]` 作为 `doc_id`（若列表为空则本用例记「待执行（未验证）：无文档数据」）；`requests.get(f'http://127.0.0.1:8001/contents/{quote(doc_id, safe="")}', timeout=30)`。
- 期望：HTTP 200；`doc` 键**恰好**为 §4.2 的 11 字段（含 `source_url`、`chunk_count`）；`chunks` 非空；每个 chunk 键**恰好**为 `chunk_id/title/parent_title/part/content`；`chunks` 按 `(part, chunk_id)` 升序；`len(chunks) == doc["chunk_count"]`；响应文本不含 `dense_vector`、`sparse_vector`、`file_title`。

**用例 6（异常：不存在的文档 404）**

- 操作：`requests.get('http://127.0.0.1:8001/contents/' + quote('不存在的文档xyz', safe=''), timeout=30)`。
- 期望：HTTP 404；JSON `{"error": "文档不存在"}`。

**用例 7（异常 mock：Milvus 读取失败 → 500）** *(mock 验证)*

- 操作（不启动服务也可，项目根直接调用路由函数）：
  ```powershell
  uv run .venv/Scripts/python.exe -c "import api.query_service as q; q.list_doc_metadata = lambda: (_ for _ in ()).throw(RuntimeError('mock milvus down')); r = q.content_list(); print(r.status_code, r.body); q.get_doc_metadata = lambda d: (_ for _ in ()).throw(RuntimeError('mock')); r2 = q.content_detail('x'); print(r2.status_code, r2.body)"
  ```
- 期望：分别输出 `500` 与 `b'{"error":"查询文档列表失败"}'`、`500` 与 `b'{"error":"查询文档详情失败"}'`；日志有 `查询内容列表失败` / `查询内容详情失败` 的 error 记录。结果记为「部分验证（mock）」。

**用例 8（页面静态 + 回归）**

- 操作：
  - `GET /content.html` → 200，`Content-Type` 含 `text/html; charset=utf-8`，正文含 `内容浏览`；
  - `GET /chat.html` → 200（M2 页面未破坏）；
  - `GET /health` → 200 `{"status":"ok"}`。
- 期望：全部满足。

**用例 9（页面功能：筛选/详情/分页/重置）**

- 操作：浏览器打开 `http://127.0.0.1:8001/content.html`（优先用无头 Edge 真实操作，同 M2 用例 10 做法；若环境不可用，改手动浏览器操作并在验收记录写「待执行（未验证）」+ 手动步骤）。
- 步骤与期望：
  1. 打开页面 → 左侧出现文档卡片（数量 = 用例 2 的 `len(items)`），`#pageInfo` 显示 `第 1 / N 页，共 total 条`；右栏显示「请选择左侧文档查看详情」；页面无「编辑/删除/重跑/上传」按钮；
  2. 在搜索框输入实际存在的关键词（如 `发脾气`）点「查询」→ 列表卡片减少且均与关键词相关；`#pageInfo` 回到第 1 页；
  3. 清空关键词并点「重置」→ 列表恢复默认、搜索框清空、右栏恢复初始提示；
  4. 点击第一张卡片 → 右栏出现文档标题、标签、元数据与切片正文（与用例 5 的 `doc.article_title`、`chunks[0].content` 片段一致），卡片高亮；
  5. 点击「下一页」（`totalPages>1` 时）→ 列表内容变化且 `#pageInfo` 页码 +1；「上一页」可返回；首页时「上一页」禁用、末页时「下一页」禁用；
  6. 若无法自动测页面，记录原因与手动验证结果，不得写「通过」。

**用例 10（回归：只读约束 + 不泄露敏感字段）**

- 操作：
  - `POST /contents`（带任意 JSON）→ 期望 405（未注册写方法）；
  - 把用例 2 列表响应、用例 5 详情响应、`/content.html` 正文拼成文本，检查不包含：`dense_vector`、`sparse_vector`、`OPENAI_API_KEY`、`MILVUS_URL`、`BGE_M3_PATH`、`MONGO_URL`、`.env`。
- 期望：405 成立；以上敏感字符串均未出现。

**验收记录回填规则**（与 M1/M2 相同）：未真实执行的用例只能写「待执行（未验证）」并注明原因；mock 验证写「部分验证（mock）」；**不得把没跑的写成「通过」**；每条通过项保留关键数字（total、条数、状态码、文案等）。

---

## 10. 待确认问题（已确认：Q1–Q10 全部采用确认结论）

| # | 问题 | 确认结论 |
|---|---|---|
| Q1 | `page` / `page_size` 解析 | **越界自动纠正、不报 422**（用户已确认）：`page` 不传/空/纯空格/非整数 → 1；整数 `<1` → 1；`page_size` 不传/空/非整数 → 20，`<1` → 1，`>100` → 100；两者均以 `str \| None` 接收后由 `parse_bounded_int` 解析；`page` 超过总页数不报错、`items=[]`、`total` 真实、`page` 原样回显 |
| Q2 | 筛选语义 | `age_group`/`problem_type` 具体值自动并入「通用」（`expand_filter_value`），`通用`/`其他` 不扩展；`content_type` 精确匹配；keyword 去空格后为空 = 不过滤，否则在 `article_title`/`scenario`/`author`/`source_file` 上不区分大小写子串匹配；**非法枚举值（不在枚举内）→ 200 且结果为空**（不 422、不报错） |
| Q3 | 排序规则 | 列表按 `doc_id` 升序（字符串升序，分页稳定）；详情 `chunks` 按 `(part, chunk_id)` 升序 |
| Q4 | 异常响应 | 不存在 `doc_id` → 404 `{"error":"文档不存在"}`；Milvus 读取异常 → 500 `{"error":"查询文档列表失败"}` / `{"error":"查询文档详情失败"}`；服务端 `logger.error(..., exc_info=True)` 记详情，不向前端返回堆栈 |
| Q5 | Milvus 访问方式 | 在 `utils/clients/milvus_utils.py` 新增 `list_doc_metadata()` / `get_doc_metadata(doc_id)` / `list_doc_chunks(doc_id)` 三个只读函数；`query` 用 `DOC_QUERY_LIMIT=16384`；集合名读 `milvus_config`；字段走 `content_constants` 白名单；**先全量取 docs 再内存筛选/分页**（数据对象 Q5，MVP 文档量小） |
| Q6 | 代码落点 | 参数解析/筛选/排序/分页/字段裁剪纯函数 + 3 个 GET 路由 + 常量 import 全部放 `api/query_service.py` 与新增的 `common/constants/content_constants.py`；不新建 service/utils 模块；不改 `processor/` |
| Q7 | 页面布局 | 单页双栏：左列表（约 360–400px）+ 右详情（自适应）；宽度 `< 900px` 时上下堆叠；初始右栏提示「请选择左侧文档查看详情」；点击卡片只更新右栏、不跳转、不做弹层 |
| Q8 | 列表交互 | `page_size` 固定 20（不提供每页条数选择）；上一页/下一页按钮 + `第 x / y 页，共 total 条`；首页/末页对应按钮禁用；改筛选后必须点「查询」或搜索框回车才请求，且 `page` 重置 1；「重置」清空所有条件、回第 1 页、右栏恢复提示；筛选下拉选项静态写在页面中，取值与 `common/constants/enums.py` 一致 |
| Q9 | 安全与展示 | 所有接口数据用 `textContent` 写入（禁止 `innerHTML` 拼接数据）；切片正文 `white-space: pre-wrap`、纯文本不渲染 Markdown；只读页无编辑/删除/重跑/上传入口；不显示向量字段、`.env`、模型路径、API Key；空值显示 `—` |
| Q10 | 验收范围 | 按 §9 用例 1–10；用例 7 为 mock（结果写「部分验证（mock）」）；用例 9 优先无头 Edge 实测，环境不可用则写「待执行（未验证）」并给出手动步骤；不新增测试依赖、不落地临时测试脚本（用完即删） |

**审核结论（2026-12-29）**：用户确认 Q1–Q10 全部采用上表结论，本文档冻结为 v1.0，作为 Claude Code + DeepSeek 实现 M3 的依据，按附录 A（实施指令）执行。实现完成后按 §9 与末尾「验收记录」表逐条回填，再更新 `docs/00-决策记录.md` 并沉淀 `spec-writer` / `dev-conventions` skill。

---

## 附录 A：给 Claude Code 的实施指令（可直接粘贴到 Claude Code）

> 使用前确认：项目在 `D:\Project\project_02\parenting_brain`；M1/M2 已实现并通过验收；虚拟机已开机（Milvus 可用，`parenting_docs`/`parenting_chunks` 有 M1 数据）；`docs/03-SPEC-M3-内容浏览链路.md` 已审核冻结为 v1.0。进入项目根后用 plan 模式先读文档再动手。

```text
请先阅读以下文档，再开始实现 M3 内容浏览链路：
1. .claude/skills/dev-conventions/SKILL.md（开发规范，必须遵守）
2. docs/01-概要设计总纲.md（v1.0 已审核，§4.3 只读内容浏览流程）
3. docs/02-数据对象设计.md（v1.0 已审核，§6.2 parenting_docs、§13.3 内容浏览接口与 DTO）
4. docs/03-SPEC-M3-内容浏览链路.md（本次实现依据，含文件清单/函数说明/伪代码/验收用例）
5. 参考现有实现：utils/clients/milvus_utils.py、api/query_service.py、page/chat.html、common/constants/enums.py、common/constants/query_constants.py

本次只实现 M3：新增 common/constants/content_constants.py、page/content.html；修改 utils/clients/milvus_utils.py（新增 3 个只读查询函数）、api/query_service.py（新增 3 个 GET 路由 content_html / content_list / content_detail 与参数解析/筛选/排序/分页/字段裁剪 helper）。
不修改 M1 导入模块、M2 问答逻辑（/query、/stream/{session_id}、/history/{session_id}、/chat.html、/health 行为保持不变）；不新增依赖（不改 pyproject.toml / uv.lock）、不新增环境变量、不接向量检索、不做内容编辑/删除/重跑/上传。
实现顺序：
1) content_constants.py；
2) milvus_utils.py 新增 list_doc_metadata / get_doc_metadata / list_doc_chunks；
3) query_service.py 新增纯函数 parse_bounded_int / filter_docs / sort_docs / paginate_items / build_doc_summary / build_doc_detail / build_chunk_items 与路由 content_html / content_list / content_detail；
4) page/content.html（原生 HTML/CSS/JS，不用框架/CDN；元素 id 与函数名按 SPEC §3.4/§7.3）；
5) 按 SPEC §9 验收用例逐条自测（用例 1–6、8、10 真实执行；用例 7 为 mock；用例 9 优先无头 Edge 实测，不可用则标待执行），把结果、证据摘要、日期回填到 docs/03-SPEC-M3-内容浏览链路.md 的「验收记录」表。
要求：
- 严格按 SPEC §3/§4/§5：字段白名单（列表 10 字段、详情 doc 11 字段、chunk 5 字段）、错误文案（文档不存在 / 查询文档列表失败 / 查询文档详情失败）、Q1 越界自动纠正（page/page_size 用 str | None 接收后手动解析，不返回 422）、Q2 筛选语义（具体值并入「通用」，非法枚举返回空结果）必须一致；
- 任何接口都不返回 dense_vector / sparse_vector / file_title；docs 与 chunks 查询统一经 milvus_utils，集合名读 milvus_config，不硬编码；
- 页面只用原生 HTML/CSS/JS，动态数据一律 textContent 写入，切片正文 white-space: pre-wrap，只读无编辑/删除/重跑/上传入口；
- 辅助函数保持纯函数可单测；日志用 common.logging.logger，禁止 print；
- 完成后运行 python -m py_compile 检查所有新增/修改的 .py 文件，列出新增/修改文件清单与验收结果；
- 验收记录不得虚报：没真实执行的写「待执行（未验证）」并注明原因，mock 验证写「部分验证（mock）」；
- 不确定的地方先问我，不要擅自改 docs/ 下已审核文档与 .claude/skills/。
```

---

## 验收记录（实现后回填）

> 回填规则：Claude Code 每跑完一条用例，把结果、证据摘要（日志/输出/查询结果）和日期填入下表；全部通过（或如实标注 mock/待执行）后，再更新 `docs/00-决策记录.md` 并沉淀 `spec-writer` / `dev-conventions` skill。

| 用例 | 结果（通过/失败/待执行/部分验证） | 证据（日志/输出摘要） | 日期 |
|---|---|---|---|
| 用例 1 | 通过 | 参数纠正输出 `[1,1,1,1,1,2]`、`[20,20,1,1,100,10]`；筛选输出依次为 `['a','b']`、`['b']`、`[]`、`['b']`、`['b']`、`['a','b','c']`，与 SPEC 期望完全一致。 | 2026-12-29 |
| 用例 2 | 通过 | `GET /contents` HTTP 200；响应键 `total,page,page_size,items`；`page=1、page_size=20、total=1、items=1`，与 `list_doc_metadata()` 总数一致；每条 item 键恰好为 10 个字段；响应文本不含 `dense_vector/sparse_vector/file_title`。 | 2026-12-29 |
| 用例 3 | 通过 | 7 组请求全部 HTTP 200（无 422）：`page_size=2` 返回 1 条且 total=1；`page=2&page_size=2` 返回 page=2、items=[]、total=1（当前总数 1，`total>2` 换页条件不适用）；`page=999` → page=999、items=[]、total=1；`page=0` → page=1；`abc/xyz` → 1/20；`page_size=500` → 100；`page_size=0` → 1 且 len(items)≤1。 | 2026-12-29 |
| 用例 4 | 通过 | `age_group=3-6岁` → 200、total=1、全部来源 age_group∈{3-6岁,通用}；`age_group=通用` → 200、total=1 且均为通用；`content_type=育儿建议` → 200、total=1 且精确匹配；`keyword=发脾气` → 200、total=1 且命中四字段之一；`keyword=zzz_不存在` → 200、total=0；`age_group=乱写` 与 `problem_type=乱写` 均 200、total=0；全空/空白筛选 total=1 与默认一致。 | 2026-12-29 |
| 用例 5 | 通过 | `GET /contents/孩子发脾气时的家庭应对方法` HTTP 200；doc 键恰好为 11 字段；`chunks=9` 且等于 `doc.chunk_count=9`；每个 chunk 键恰好 5 字段；按 `(part, chunk_id)` 升序；响应文本不含向量字段/`file_title`。 | 2026-12-29 |
| 用例 6 | 通过 | `GET /contents/不存在的文档xyz` → HTTP 404，`{"error": "文档不存在"}`。 | 2026-12-29 |
| 用例 7 | 部分验证（mock） | mock `list_doc_metadata` 抛 `RuntimeError` → `content_list()` 返回 500 `{"error":"查询文档列表失败"}`；mock `get_doc_metadata` 抛异常 → `content_detail('x')` 返回 500 `{"error":"查询文档详情失败"}`；日志记录 `查询内容列表失败` / `查询内容详情失败`。 | 2026-12-29 |
| 用例 8 | 通过 | `GET /content.html` → 200、`text/html; charset=utf-8`，正文含“内容浏览”；`GET /chat.html` → 200；`GET /health` → 200 `{"status":"ok"}`。 | 2026-12-29 |
| 用例 9 | 通过 | 无头 Edge 实测：初始卡片 1 张、`第 1 / 1 页，共 1 条`、右栏提示“请选择左侧文档查看详情”、无编辑/删除/重跑/上传控件；搜索“发脾气”后卡片 1 张且回第 1 页；重置后关键词清空、列表恢复、右栏恢复提示；点击首卡片后标题一致、9 条切片、首条正文前缀与接口一致、卡片高亮 1 张、元数据完整；当前仅 1 篇文档 `totalPages=1`，上一页/下一页均禁用（换页点击条件不适用）。 | 2026-12-29 |
| 用例 10 | 通过 | `POST /contents` → HTTP 405；列表响应、详情响应与 `/content.html` 正文拼接后不含 `dense_vector`、`sparse_vector`、`file_title`、`OPENAI_API_KEY`、`MILVUS_URL`、`BGE_M3_PATH`、`MONGO_URL`、`.env`。 | 2026-12-29 |
