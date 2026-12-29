# SPEC - M1 内容导入链路（v1.0 已审核）

| 项 | 内容 |
|---|---|
| 模块编号 | M1 |
| 模块名称 | 内容导入链路（Import Pipeline） |
| 文档版本 | v1.0（已审核，冻结） |
| 日期 | 2026-12-28 |
| 状态 | 已审核通过（Q1–Q7 全部采用，见 `docs/00-决策记录.md` D11）；作为 Claude Code + DeepSeek 的实现依据；实现后回填验收结果 |
| 依赖 | M0 公共层（配置 / 常量 / 日志 / 工具 / 客户端 / 模型封装）、`docs/02-数据对象设计.md`（v1.0 已审核） |
| 上游 | 导入服务 API（`api/file_import_service.py`，端口 8000，包含在 M1 内） |
| 下游 | M2 检索问答（读 `parenting_chunks` / `parenting_docs`）、M3 内容浏览（读 `parenting_docs` + `parenting_chunks`） |
| 参考旧项目 | `shopkeeper_brain/processor/import_processor/`、`api/file_import_service.py`、`common/config/`、`utils/`、`common/prompt/image_summary.prompt` |
| 说明 | 本 SPEC 只定义设计，不写完整可运行代码；代码由 Claude Code + DeepSeek 按本文件实现 |

**章节导航**：1 目标边界 → 2 核心流程 → 3 核心处理逻辑 → 4 数据结构 → 5 接口设计 → 6 程序文件清单 → 7 函数说明 → 8 伪代码 → 9 验收用例 → 10 待确认问题 → 附录 A 提示词模板 → 附录 B 给 Claude Code 的实施指令。

---

## 1. 模块目标与边界

### 1.1 做什么（MVP 必须）

| # | 目标 | 验收口径 |
|---|---|---|
| G1 | 文件上传与任务状态 | `POST /upload` 上传 PDF/MD/TXT；`GET /status/{task_id}` 返回 pending/processing/completed/failed、节点中文进度、error |
| G2 | 入口分流 | `.pdf` 走 MinerU→MD；`.md`/`.txt` 直接走 MD 链路 |
| G3 | 图片摘要（D3） | PDF/MD 中存在图片时，`node_md_img` 调用 VLM 生成摘要写回 Markdown，并把图片上传 MinIO |
| G4 | 语义切分 | 标题栈 + 递归切分 + 短块合并，产出带 `chunk_id` 的 chunks，并本地备份 JSON |
| G5 | 元数据抽取（核心改造） | `node_metadata_extract` 用 LLM 一次抽取文档级元数据，归一化兜底后回填到 `chunks` 与 `doc_metadata` |
| G6 | 混合向量 | BGE-M3 生成 chunk 的 dense/sparse 向量 + 文档级向量（标题 + 场景） |
| G7 | 双集合入库 | 幂等写入 Milvus `parenting_chunks` 与 `parenting_docs`；原始文件上传 MinIO，回填 `source_path` |
| G8 | 异常隔离 | 单个任务失败只标记该任务 failed 并记录 error，不拖垮服务；失败不影响服务继续接收新任务 |

### 1.2 不做什么（划清边界）

- 不做检索/问答（M2）、不做 `content.html` 与 `/contents` 只读接口（M3）；但 M1 必须把 `parenting_docs` / `parenting_chunks` 的数据写对，供 M2/M3 直接读。
- 不做内容编辑/删除/重新入库 API、不做增量更新与版本管理。
- 不做登录鉴权、多租户、任务持久化（任务状态仅内存，重启丢失可接受 D7）。
- 不做 MCP 联网搜索（D2，M2 才涉及）、不做高风险话术（D8，M2 才涉及）。
- 不改运行期 LLM 配置：继续用 `.env` 现有百炼 `qwen-flash`（D1）。

### 1.3 上下游依赖图

```text
import.html
   │ POST /upload（file）
   ▼
api/file_import_service.py :8000
   │ BackgroundTasks → run_graph(task_id, local_dir, local_file_path)
   ▼
Import Graph（processor/import_processor/main_graph.py）
   node_entry
     ├─ .pdf → node_pdf_to_md ─┐
     └─ .md/.txt → ────────────┴→ node_md_img → node_document_split
                                                    → node_metadata_extract
                                                    → node_bge_embedding
                                                    → node_import_milvus → END
   ▼ 写入
Milvus（parenting_chunks / parenting_docs）· MinIO（raw / images）
```

---

## 2. 核心流程

### 2.1 端到端步骤

| 步骤 | 位置 | 输入 | 输出 / 写入 | 说明 |
|---|---|---|---|---|
| 1 | `GET /import` 或 `GET /import.html` | — | `page/import.html` | 导入页面（两个路由都指向同一页面） |
| 2 | `POST /upload`（`file_import_service.py`） | `multipart/form-data` 的 `file` | `{"task_id", "filename", "status": "processing"}` | 校验扩展名/大小 → 落盘 → 初始化任务 → 注册后台任务 |
| 3 | `run_graph` | `task_id`、`local_dir`、`local_file_path` | 任务状态 completed / failed | 构造默认 state，`import_app.invoke(state)`；异常写 `error` 并置 failed |
| 4 | `node_entry` | `local_file_path` | `is_md_read_enabled` / `is_pdf_read_enabled`、`pdf_path` / `md_path`、`file_title`、`source_file`、`source_path`、`doc_metadata` 初始骨架 | 按扩展名分流；不支持的扩展名 `raise ValueError` |
| 5 | `node_pdf_to_md`（仅 PDF） | `pdf_path`、`local_dir` | `md_path`、`md_content` | MinerU 申请上传→上传→轮询→下载解压→选 MD→重命名为 `{stem}.md` |
| 6 | `node_md_img` | `md_path`、`file_title` | `md_content`（含图片摘要与 MinIO 地址）、`md_path`（`_new.md`） | 无图片目录/无图片直接跳过；有图片走 VLM + MinIO |
| 7 | `node_document_split` | `md_content`、`md_path`、`file_title` | `chunks`（含 `chunk_id`）、本地 `{stem}.json` | 标题栈切分 → 超长递归切分 → 短块合并 → 补 `parent_title`/`part` → 编 `chunk_id` |
| 8 | `node_metadata_extract` | `chunks`、`file_title` | `doc_metadata` 全字段；`chunks` 回填元数据 | LLM 抽 JSON → 清洗解析 → 枚举归一化 → 回填所有 chunk |
| 9 | `node_bge_embedding` | `chunks`、`doc_metadata` | `chunks` 加 `dense_vector`/`sparse_vector`；`doc_metadata` 加文档向量；`embeddings_content` | chunk 文本 = `article_title + "\n" + content`；文档文本 = `article_title + "\n" + scenario` |
| 10 | `node_import_milvus` | `embeddings_content`、`doc_metadata`、`task_id`、`local_file_path` | Milvus 两集合数据、MinIO 原始文件、`source_path` 回填 | 建集合 → 上传原文件 → 截断/组行 → 删旧 → 插新（chunks + docs） |
| 11 | `GET /status/{task_id}` | `task_id` | `TaskStatusResponse` | 轮询节点进度与状态；不存在返回 404 |
| 12 | `page/import.html` | 用户操作 | 上传 + 轮询展示 | 适配新的单文件响应 `task_id` 与中文节点名 |

### 2.2 图结构（LangGraph）

```python
workflow = StateGraph(ImportGraphState)
workflow.add_node("node_entry", node_entry)
workflow.add_node("node_pdf_to_md", node_pdf_to_md)
workflow.add_node("node_md_img", node_md_img)
workflow.add_node("node_document_split", node_document_split)
workflow.add_node("node_metadata_extract", node_metadata_extract)
workflow.add_node("node_bge_embedding", node_bge_embedding)
workflow.add_node("node_import_milvus", node_import_milvus)

workflow.set_entry_point("node_entry")
# 条件边：node_entry -> node_pdf_to_md（PDF）| node_md_img（MD/TXT）
workflow.add_edge("node_pdf_to_md", "node_md_img")
workflow.add_edge("node_md_img", "node_document_split")
workflow.add_edge("node_document_split", "node_metadata_extract")
workflow.add_edge("node_metadata_extract", "node_bge_embedding")
workflow.add_edge("node_bge_embedding", "node_import_milvus")
workflow.add_edge("node_import_milvus", END)
import_app = workflow.compile()   # 旧项目叫 kb_import_app，新项目改名 import_app
```

- `route_after_entry(state)`：`is_md_read_enabled` → `"node_md_img"`；`is_pdf_read_enabled` → `"node_pdf_to_md"`；否则 `raise ValueError("不支持的文件类型")`（不再静默 END，避免任务被误标 completed）。
- 条件边显式传 `path_map`：`{"node_md_img": "node_md_img", "node_pdf_to_md": "node_pdf_to_md"}`。

### 2.3 任务状态机

```text
pending ──(run_graph 开始)──> processing ──(图执行成功)──> completed
                                    └──(任一节点抛异常)──> failed（error 记录异常信息）
```

- 节点中文名映射（`utils/task_utils.py::_NODE_NAME_TO_CN`）必须包含：

| key | 中文 |
|---|---|
| `upload_file` | 开始上传文件 |
| `node_entry` | 检查文件 |
| `node_pdf_to_md` | PDF转Markdown |
| `node_md_img` | 图片摘要处理 |
| `node_document_split` | 文档切分 |
| `node_metadata_extract` | 元数据抽取 |
| `node_bge_embedding` | 向量生成 |
| `node_import_milvus` | 导入向量库 |
| `END` / `__end__` | 处理完成 |

---

## 3. 核心处理逻辑

> 每个小节按「输入 → 处理步骤 → 输出 → 异常分支」写，函数签名详见 §7。

### 3.1 上传与任务编排（`api/file_import_service.py`）

**`validate_upload_file(filename: str, size: int)`**

- 输入：上传文件名、字节数。
- 处理：
  1. 取 `suffix = Path(filename).suffix.lower()`，必须在 `SUPPORTED_EXTENSIONS = {".pdf", ".md", ".txt"}` 内，否则抛 `ValueError("仅支持 PDF / MD / TXT 文件")`。
  2. `size <= 0` → `ValueError("文件内容为空")`；`size > MAX_UPLOAD_SIZE_MB * 1024 * 1024`（默认 50MB）→ `ValueError("文件超过 50MB 限制")`。
- 输出：无（校验通过继续）。

**`save_upload_file(file: UploadFile, task_id: str)`**

- 输入：上传对象、任务 ID。
- 处理：
  1. `safe_name = Path(file.filename).name`（去掉路径，防目录穿越）。
  2. `local_dir = PROJECT_ROOT / "output" / today_str / task_id`（`today_str = datetime.today().strftime("%Y%m%d")`）。
  3. `local_dir.mkdir(parents=True, exist_ok=True)`；`local_file_path = local_dir / safe_name`。
  4. `local_file_path.write_bytes(await file.read())`。
- 输出：`(local_dir: Path, local_file_path: Path)`。
- 异常：写盘失败向上抛，接口层返回 500 `{"error": ...}`。

**`POST /upload` 处理顺序**

1. 读 `data = await file.read()` → `validate_upload_file(file.filename, len(data))`；校验失败返回 HTTP 400 `{"error": "..."}`（不建任务）。
2. 生成 `task_id = uuid.uuid4().hex[:16]`。
3. `add_running_task(task_id, "upload_file")`。
4. 落盘（用已读出的 `data` 写文件，避免二次读取）→ `add_done_task(task_id, "upload_file")`。
5. `update_task_status(task_id, TASK_STATUS_PROCESSING)`；记录任务元信息（`filename`、`created_at`、`updated_at`）。
6. `background_tasks.add_task(run_graph, task_id, str(local_dir), str(local_file_path))`。
7. 返回 `{"task_id": task_id, "filename": safe_name, "status": "processing"}`。

**`run_graph(task_id, local_dir, local_file_path)`**

1. `update_task_status(task_id, TASK_STATUS_PROCESSING)`（并更新 `updated_at`）。
2. `init_state = create_import_default_state(task_id=task_id, local_dir=local_dir, local_file_path=local_file_path)`。
3. `import_app.invoke(init_state)`。
4. 成功：`update_task_status(task_id, TASK_STATUS_COMPLETED)`。
5. 任意异常：`update_task_status(task_id, TASK_STATUS_FAILED)`；`set_task_result(task_id, "error", str(e))`；`logger.error(..., exc_info=True)`；**不向外抛**（后台线程吞掉，服务不受影响）。

### 3.2 `node_entry`

- 输入：`state["local_file_path"]`。
- 处理：
  1. 非空校验；`Path(local_file_path).is_file()` 不成立 → `raise ValueError`。
  2. `suffix = path.suffix.lower()`：
     - `.md` / `.txt`：`state["md_path"] = local_file_path`、`state["pdf_path"] = ""`、`is_md_read_enabled=True`、`is_pdf_read_enabled=False`。
     - `.pdf`：`state["pdf_path"] = local_file_path`、`state["md_path"] = ""`、`is_pdf_read_enabled=True`、`is_md_read_enabled=False`。
     - 其他：`raise ValueError(f"不支持的文件类型: {suffix}")`。
  3. `file_title = path.stem`（为空则用 `task_id`）；`source_file = path.name`。
  4. `source_path`：本地相对路径（相对 `PROJECT_ROOT`，POSIX 风格字符串；无法求相对路径则用绝对路径字符串）。
  5. 初始化 `doc_metadata` 骨架（后续被 `node_metadata_extract` 覆盖正文值）：
     ```json
     {"file_title": file_title, "article_title": file_title, "author": "未知",
      "content_type": "其他", "age_group": "其他", "problem_type": "其他",
      "scenario": "", "source_file": source_file, "source_path": source_path, "source_url": ""}
     ```
  6. 写回 `state["file_title"]`、`state["source_file"]`、`state["source_path"]`、`state["doc_metadata"]`。
- 输出：更新后的 state。
- 异常：路径为空/不存在/扩展名不支持 → `ValueError`，由 `run_graph` 标记 failed。

### 3.3 `node_pdf_to_md`（复用旧实现）

- 输入：`state["pdf_path"]`、`state["local_dir"]`。
- 处理（3 个 `@step_log` 子函数）：
  1. `step_1_validate_and_get_data(state)`：`pdf_path` 为空 → `ValueError`；`local_dir` 为空默认 `PROJECT_ROOT / "output" / 日期 / task_id`；`pdf_path` 不是文件 → `ValueError`；`local_dir` 不存在则 `mkdir(parents=True, exist_ok=True)`；返回 `(pdf_path_obj, local_dir_obj)`。
  2. `step_2_upload_and_poll(pdf_path_obj)`：
     - 校验 `mineru_config.base_url` / `api_key`，缺失 → `ValueError`。
     - `POST {base_url}/file-urls/batch`，body `{"files": [{"name": pdf 文件名, "data_id": stem}], "model_version": "vlm"}`，Header `Authorization: Bearer {api_key}`；HTTP 非 200 或 `code != 0` → `RuntimeError`；取 `file_urls[0]`、`batch_id`。
     - `requests.Session(trust_env=False).put(file_url, data=pdf_bytes)`，非 200 → `RuntimeError`。
     - 轮询 `GET {base_url}/extract-results/batch/{batch_id}`：超时 600s（`TimeoutError`）；请求异常或 5xx 等 3s 重试；`code != 0` → `RuntimeError`；`state == "done"` → 返回 `full_zip_url`（为空则 `RuntimeError`）；`failed` → `RuntimeError(err_msg)`；其他状态等 3s 继续。
  3. `step_3_download_and_extract(zip_url, local_dir_obj, stem)`：
     - 下载 zip（timeout 60s）→ 保存 `{local_dir}/{stem}_result.zip`；
     - 解压到 `{local_dir}/{stem}/`（已存在先 `shutil.rmtree` 再建）；
     - `rglob("*.md")` 为空 → `RuntimeError`；
     - 选 MD 优先级：同名 `{stem}.md` → `full.md`（忽略大小写）→ 第一个；
     - 统一重命名为 `{stem}.md` 并返回绝对路径（`Path`）。
- 输出：`state["md_path"] = str(md_path_obj)`（**必须是 str，不能直接存 Path**，否则后续 `state.get("md_path")` 拼路径/序列化出问题）；`state["md_content"]` 留待 `node_md_img` 读取。
- 异常：全部向上抛，不吞；`run_graph` 统一置 failed。

### 3.4 `node_md_img`（VLM 图片摘要，D3 必做）

- 输入：`state["md_path"]`、`state["file_title"]`。
- 处理：
  1. `step_1_validate_and_get_data(state)`：`md_path` 为空/不是文件 → `ValueError`/`FileNotFoundError`；读取 `md_content = md_path_obj.read_text(encoding="utf-8")` 写入 `state["md_content"]`；图片目录 = `md_path_obj.parent / "images"`。
  2. 无图片短路：图片目录不存在或目录下无文件 → `logger.info` + `add_done_task` + 返回 state（`md_content` 已写入）。TXT/MD 无图片时走这里。
  3. `step_2_scan_images(md_content, images_dir_obj)`：
     - 遍历目录项；`is_supported_image(name)`（后缀属于 `{.jpg, .jpeg, .png, .gif, .bmp, .webp}`，忽略大小写）否则跳过。
     - 正则 `r"!\[.*?\]\(.*?" + re.escape(image_name) + r".*?\)"` 在 `md_content` 中查找；未引用则跳过（记录 warning）。
     - 截取匹配位置前 100 字符、后 100 字符作为上下文；加入 `(image_name, image_abs_path, (pre, post))`。
     - 返回列表；列表为空同样短路返回。
  4. `step_3_image_summary(image_info_list, file_title)`：
     - `vl_model = get_llm_client(model=lm_config.vl_model)`（模型未配 → `ValueError`，向上抛使任务 failed，不静默跳过）。
     - 对每张图片**单独 try/except**：
       - `prompt_text = load_prompt("image_summary", root_folder=file_title, image_content=(pre, post))`（占位符 `{root_folder}`、`{image_content[0]}`、`{image_content[1]}`）。
       - 读字节 → base64 → `data:{mime};base64,{b64}`，`mime = guess_type(image_name)[0] or "image/png"`。
       - `HumanMessage(content=[{"type": "text", "text": prompt_text}, {"type": "image_url", "image_url": {"url": data_url}}])`。
       - `chain = vl_model | StrOutputParser()`；`summary = chain.invoke([message])`。
       - 清洗：去首尾空白、换行替换为空格，截断 100 字符。
       - 失败：`logger.warning(..., exc_info=True)`，跳过该图（不写入 `image_summary_dict`，Markdown 保留原图）。
     - 返回 `{image_name: summary}`。
  5. `step_4_upload_images_get_url(image_info_list, file_title)`：
     - `minio_client = get_minio_client()`（内部确保 bucket 存在）。
     - 先删除旧前缀 `images/{file_title}/` 下对象（`list_objects` + `DeleteObject` + 遍历 `remove_objects` 触发，旧项目写法保留）。
     - 逐张 `fput_object(bucket_name, object_name=f"images/{file_title}/{image_name}", file_path, content_type=guess_type(image_name)[0])`；失败仅 `logger.warning` 跳过。
     - 返回 `{image_name: image_url}`，URL 规则：`http://{endpoint}/{bucket}/images/{file_title}/{image_name}`（`endpoint` 已含协议/端口；若 `minio_secure` 为 True 用 `https://`；拼前去掉多余 `/`）。
  6. `step_5_md_content_image_replace(md_content, image_summary_dict, image_url_dict)`：
     - 遍历 `image_summary_dict`，正则同步骤 3（`re.compile`，`sub` 必须用 `lambda _: replacement` 避免反向引用）。
     - `summary` 与 `url` 都有 → `f"![{summary}]({url})"`；
     - 只有 `summary`（上传失败）→ `f"![{summary}]({原图片相对路径})"`（保留原路径，仅把 alt 换成摘要）；
     - 没摘要 → 不替换。
  7. `step_6_backup_new_md_content(md_content_new, md_path_obj)`：写 `{stem}_new.md`（UTF-8），返回路径字符串。
  8. 更新 `state["md_path"] = str(new_md_path)`、`state["md_content"] = md_content_new`。
- 输出：state。
- 异常：`md_path` 校验失败/读取失败/VLM 模型配置缺失 → 抛异常；单张图片 VLM 失败或 MinIO 上传失败 → 跳过该图继续。
- **注意**：替换后的 `md_path` 变成 `{stem}_new.md`，后续 `node_document_split` 的备份 JSON 用 `{md_path.stem}.json`（即 `{stem}_new.json`），属预期行为。

### 3.5 `node_document_split`（复用旧实现 + `chunk_id`）

常量：`CHUNK_MAX_SIZE = 1000`、`CHUNK_SIZE = 600`、`CHUNK_OVERLAP = 50`、`CHUNK_MIN = 400`。

- 输入：`state["md_content"]`、`state["md_path"]`、`state["file_title"]`。
- 处理：
  1. `step_1_validate_get_data(state)`：`md_content` 为空时尝试从 `md_path` 读（`md_path` 空/不存在 → `ValueError`）；`file_title` 为空用 `md_path` 的 stem 回填；换行统一为 `\n`；返回 `(md_content, file_title, md_path)`。
  2. `step_2_split_document_by_title(md_content, file_title)`：
     - 按行遍历：空行跳过；``` / ~~~ 翻转 `is_code`，代码块内全部当正文；标题正则 `^#{1,6}\s.+`；`is_code` 时标题当正文。
     - 遇到新标题：如果已有 `current_title` 且有正文，先把孤儿行（第一个标题前的正文）拼到正文前，产出 `{file_title, title: current_title, content: current_title + "\n" + 正文}`；清空正文缓存。
     - 维护 `heading_stack`：标题级别 = 行首 `#` 数量；`while len(stack) < level: append(None)`；`stack = stack[:level]`；`stack[level-1] = 标题行`；`current_title = "_".join(非空标题)`（**与旧项目一致：title 含 `#` 前缀的标题路径，用 `_` 连接**）。
     - 收尾：剩余正文按同样逻辑结算；若从未出现标题但有孤儿行 → `{file_title, title: file_title, content: 孤儿行拼接}`。
     - 返回列表 `chunks_by_title`；为空 → `raise ValueError("文档未切出任何切片")`。
  3. `step_3_refine_split_and_merge_chunks(chunks)`：
     - 超长：`len(content) > CHUNK_SIZE` → `_split_chunk_content`：
       - `prefix = title + "\n"`；`real_content = content[len(prefix):]`；
       - `RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE - len(prefix), chunk_overlap=CHUNK_OVERLAP, separators=["\n\n","\n","。","！","？","；","，"," "])`；
       - `enumerate(..., start=1)`：`{file_title, parent_title: 原标题, part: index, title: f"{原标题}_{index}", content: prefix + text}`。
     - 短块合并 `_merge_chunk_content`：相邻 `base` 与 `next`；若 `len(base.content) < CHUNK_MIN` 且 `parent_title` 相同且合并后（base.content + "\n" + next 去掉自身前缀标题后的正文）≤ `CHUNK_MAX_SIZE` 则合并，否则各自成块；收尾追加剩余 `base`。
  4. `step_4_padding_chunks_metadata(chunks)`：缺 `parent_title` → = `title`；缺 `part` → = `1`。
  5. `step_5_assign_chunk_ids_and_backup(chunks, md_path, file_title)`：
     - 给每个 chunk 设 `chunk_id = f"{file_title}#{seq:04d}"`（`seq` 从 0 全局递增）；
     - 同步 `chunk["file_title"] = file_title`；
     - 备份 JSON 到 `md_path.with_name(md_path.stem + ".json")`（`json.dumps(chunks, ensure_ascii=False, indent=4)`）。
  6. `state["chunks"] = chunks`。
- 输出：`chunks` 字段：`chunk_id, content, title, parent_title, part, file_title`（元数据字段由下一节点补）。
- 异常：`md_content` 与 `md_path` 均不可用、读文件失败、切分结果为空 → `ValueError`/`FileNotFoundError`。

### 3.6 `node_metadata_extract`（新增，替代旧 `node_item_name_recognition`）

常量：`METADATA_CONTEXT_K = 5`、`METADATA_CONTEXT_MAX_CHARS = 3000`。

- 输入：`state["chunks"]`、`state["file_title"]`、`state["doc_metadata"]`（骨架）。
- 处理：
  1. `step_1_validate_and_get_data(state)`：`chunks` 为空 → `ValueError`；`file_title` 为空 → 用 `state["doc_metadata"].get("file_title")`，仍为空 → `ValueError`；返回 `(chunks, file_title)`。
  2. `build_context(chunks)`：取前 5 个 chunk 拼 `f"标题:{parent_title or title}\n内容:{content}\n"`，总长截断 3000 字符。
  3. `call_llm_extract_metadata(context, file_title) -> dict | None`：
     - `llm = get_llm_client()`；`prompt_text = load_prompt("metadata_extract", file_title=file_title, context=context)`；
     - `chain = llm | StrOutputParser()`；`raw = chain.invoke([HumanMessage(content=prompt_text)])`；
     - `parse_metadata_json(raw)`：去空白 → 去 Markdown 代码块围栏（```json / ```）→ 截取第一个 `{` 到最后一个 `}` → `json.loads`；失败返回 `None`。
     - 若 `None`：**重试 1 次**，prompt 末尾追加 `"\n注意：只输出 JSON 对象，不要输出 Markdown 代码块或解释文字。"`；仍失败 → 返回 `None`。
     - LLM 调用异常（网络/限流）：记录 `logger.warning(..., exc_info=True)`，返回 `None`（**不抛异常，导入继续走兜底**）。
  4. `normalize_metadata(raw: dict | None, file_title: str, base_metadata: dict) -> dict`：
     - `raw = raw or {}`；
     - `article_title = str(raw.get("article_title") or "").strip() or file_title`，截断 512；
     - `author = str(raw.get("author") or "").strip() or "未知"`，截断 256；
     - `content_type = normalize_content_type(raw.get("content_type"))`（非法/缺失 → `其他`）；
     - `age_group = normalize_age_group(raw.get("age_group"))` → 非法/缺失 → `其他`；
     - `problem_type = normalize_problem_type(raw.get("problem_type"))` → 非法/缺失 → `其他`；
     - `scenario = str(raw.get("scenario") or "").strip()[:2048]`；
     - 保留 `base_metadata` 里的 `file_title/source_file/source_path/source_url`（不覆盖）；
     - 返回完整 `DocMetadata` 字典。
  5. `backfill_metadata_to_chunks(chunks, metadata)`：每个 chunk 写入 `article_title, author, content_type, age_group, problem_type, scenario, source_file, source_path, source_url, file_title`（值取 metadata）。
  6. 写回 `state["doc_metadata"] = metadata`、`state["chunks"] = chunks`。
- 输出：`doc_metadata` 全字段 + chunks 元数据回填。
- 异常：`chunks`/`file_title` 缺失 → `ValueError`；LLM 失败/非法 JSON → 兜底不抛（日志 warning）。
- **注意**：与旧 `node_item_name_recognition` 不同，本节点**不创建集合、不写 Milvus**（旧节点里混了 `creat_milvus_collection` 与 `insert_item_name`，新项目统一收口到 `node_import_milvus`）。

### 3.7 `node_bge_embedding`

常量：`EMBEDDING_BATCH_SIZE = 5`。

- 输入：`state["chunks"]`、`state["doc_metadata"]`。
- 处理：
  1. `step_1_validate_and_get_data(state)`：`chunks` 为空 → `ValueError`。
  2. `build_chunk_embed_text(chunk)`：`article_title = chunk.get("article_title") or ""`；返回 `f"{article_title}\n{chunk['content']}"`。
  3. `batch_generate_chunk_vectors(chunks)`：
     - 按批 5 条：`texts = [build_chunk_embed_text(c) for c in batch]`；`result = generate_embeddings(texts)`（返回 `{"dense": [...], "sparse": [...]}`）；
     - 逐条写 `chunk["dense_vector"] = result["dense"][i]`（1024 维 list[float]）、`chunk["sparse_vector"] = result["sparse"][i]`（dict[int, float]；若 key 为字符串则转 int）；
     - 校验：dense 长度必须为 1024，否则 `raise ValueError`；sparse 为空 dict 时 `logger.warning`（不强退，Milvus sparse 需非空时由 embedding 层保证）。
  4. `generate_doc_vector(metadata)`：
     - `doc_text = f"{metadata.get('article_title','')}\n{metadata.get('scenario','')}".strip()`；
     - `result = generate_embeddings([doc_text])`；写 `metadata["dense_vector"] = result["dense"][0]`、`metadata["sparse_vector"] = result["sparse"][0]`。
  5. 写回 `state["doc_metadata"] = metadata`；`state["embeddings_content"] = chunks`（与 chunks 是同一批对象，包含向量）。
- 输出：chunks 带向量；`embeddings_content` = 待入库行；`doc_metadata` 带文档向量。
- 异常：`chunks` 为空、模型加载/推理异常、维度不符 → 抛异常，任务 failed。

### 3.8 `node_import_milvus`

- 输入：`state["embeddings_content"]`、`state["doc_metadata"]`、`state["chunks"]`、`state["task_id"]`、`state["local_file_path"]`、`state["source_file"]`。
- 处理：
  1. `step_1_validate_and_get_data(state)`：`embeddings_content` 为空 → `ValueError`；取 `metadata = state["doc_metadata"]`，缺 `file_title` → `ValueError`；每行必须有 `chunk_id/content/dense_vector/sparse_vector`，缺失 → `ValueError`。
  2. `ensure_chunks_collection()`：
     - `client = get_milvus_client()`；`client.has_collection(chunks_collection)` 为真 → `logger.warning` 返回；
     - 否则按数据对象设计 §6.1 建 schema（`auto_id=False`、`enable_dynamic_field=True`、字段与 `max_length` 全量显式声明）+ 索引（dense HNSW/COSINE/M=64/efConstruction=100；sparse SPARSE_INVERTED_INDEX/IP/DAAT_MAXSCORE）+ `create_collection`；`logger.success`。
  3. `ensure_docs_collection()`：按数据对象设计 §6.2 建集合（`doc_id` 主键、元数据字段 + `chunk_count` + 文档向量 + 同款索引）。
  4. `upload_raw_file_to_minio(state) -> str`：
     - `minio_client = get_minio_client()`；`object_name = f"raw/{task_id}/{source_file}"`；
     - `fput_object(bucket, object_name, local_file_path)`（先删同 key 旧对象可选）；
     - 成功返回 `object_name`；失败 `logger.warning(..., exc_info=True)` 并返回原 `state.get("source_path", "")`（不阻断入库）。
  5. `source_path = upload_raw_file_to_minio(state)`；写回 `metadata["source_path"] = source_path`，并回填每个 chunk 的 `source_path`。
  6. `prepare_chunk_rows(chunks, metadata) -> list[dict]`：
     - 每行取数据对象设计 §4.1 全部 17 个字段（`chunk_id` 为字符串主键；`part` int；字符串全部经 `truncate_field` 按 §3/§4 上限截断；缺失的元数据字段用 metadata 兜底）；只包含 Milvus 字段，不额外带 `__*` 字段。
     - `chunk_count = len(rows)` 写回 `metadata["chunk_count"]`。
  7. `prepare_doc_row(metadata, chunks) -> dict`：
     - `doc_id = metadata["file_title"]`；填充 `file_title/article_title/author/content_type/age_group/problem_type/scenario/source_file/source_path/source_url/chunk_count/dense_vector/sparse_vector`（字符串截断；`chunk_count = len(chunks)`）。
  8. `insert_chunks(rows, file_title)`：
     - `escaped = escape_milvus_string(file_title)`；
     - `client.delete(collection_name=chunks_collection, filter=f'file_title == "{escaped}"')`；
     - 分批 `BATCH_SIZE = 100` 调 `client.insert(collection_name=chunks_collection, data=batch)`；
     - `logger.info` 记录删除与插入数量。
  9. `insert_doc(row, doc_id)`：
     - `escaped = escape_milvus_string(doc_id)`；
     - `client.delete(collection_name=docs_collection, filter=f'doc_id == "{escaped}"')`；
     - `client.insert(collection_name=docs_collection, data=[row])`。
  10. 写回 `state["doc_metadata"] = metadata`。
- 输出：两集合新数据；state 更新。
- 异常：Milvus/MinIO 连接或写入异常向上抛 → `run_graph` 置 failed 并记录 error，服务继续可用。
- **顺序约束**：先校验 & 组行，再删旧、再插新；不要先删再校验。

### 3.9 枚举归一化（`common/constants/enums.py`）

- 三个 `normalize_*`：`strip()` 后与合法元组精确匹配；不在其中/`None`/空 → `"其他"`；不做模糊匹配（LLM 必须在 prompt 里被约束为枚举值）。
- `expand_filter_value(value)`：具体值返回 `[value, "通用"]`；值为 `"通用"` / `"其他"` / 空返回原样（M2 使用，M1 先实现并单测）。

---

## 4. 数据结构

### 4.1 `ImportGraphState`（`processor/import_processor/state.py`）

| 字段 | 类型 | 默认值 | 谁写入 | 谁消费 |
|---|---|---|---|---|
| `task_id` | str | `""` | API | 所有节点（任务登记）、`node_import_milvus`（MinIO key） |
| `is_pdf_read_enabled` | bool | `False` | `node_entry` | `route_after_entry` |
| `is_md_read_enabled` | bool | `False` | `node_entry` | `route_after_entry` |
| `local_dir` | str | `""` | API | `node_pdf_to_md` |
| `local_file_path` | str | `""` | API | `node_entry`、`node_import_milvus` |
| `file_title` | str | `""` | `node_entry` | 切分/元数据/入库 |
| `pdf_path` | str | `""` | `node_entry` | `node_pdf_to_md` |
| `md_path` | str | `""` | `node_entry`（MD/TXT）、`node_pdf_to_md`、`node_md_img` | `node_md_img`、`node_document_split` |
| `md_content` | str | `""` | `node_md_img`、`node_document_split`（兜底读文件） | `node_document_split` |
| `chunks` | list[dict] | `[]` | `node_document_split` → `node_metadata_extract` → `node_bge_embedding` | 后续节点 |
| `doc_metadata` | dict | `{}` | `node_entry` 骨架 → `node_metadata_extract` → `node_bge_embedding`（向量）→ `node_import_milvus`（`source_path`/`chunk_count`） | 入库 |
| `embeddings_content` | list[dict] | `[]` | `node_bge_embedding` | `node_import_milvus` |
| `source_file` | str | `""` | `node_entry` | `node_import_milvus`（MinIO raw key） |
| `source_path` | str | `""` | `node_entry`（本地相对路径）→ `node_import_milvus`（MinIO key） | `node_import_milvus` |

- 函数：`create_import_default_state(**overrides)`（深拷贝后 `update`）、`get_default_state()`（深拷贝）。
- 默认值示例见 `docs/02-数据对象设计.md` §5。
- **注意**：`source_file` / `source_path` 两个顶层字段是 M1 相对数据对象设计 §5 的补充（用于 raw 上传与避免反复读 `doc_metadata`）；`doc_metadata` 内仍保留同名键。

### 4.2 `doc_metadata` 演进（最终写入 `parenting_docs`）

| 阶段 | 新增/变化字段 |
|---|---|
| `node_entry` | `file_title`、`article_title`(=file_title)、`author`="未知"、`content_type`/`age_group`/`problem_type`="其他"、`scenario`=""、`source_file`、`source_path`（本地相对路径）、`source_url`="" |
| `node_metadata_extract` | `article_title`、`author`、`content_type`、`age_group`、`problem_type`、`scenario`（归一化后） |
| `node_bge_embedding` | `dense_vector`、`sparse_vector`（文档向量） |
| `node_import_milvus` | `source_path`（MinIO key `raw/{task_id}/{source_file}`，上传失败保留原值）、`chunk_count`、`doc_id`(=file_title) |

字段上限（`common/constants/schema_limits.py`）：`file_title/article_title/title/parent_title 1024`、`author 512`、`content_type/age_group/problem_type 64`、`scenario 4096`、`source_file 1024`、`source_path/source_url 2048`、`content 65535`、`chunk_id 128`。

### 4.3 `chunks` 单条结构（入库前 `embeddings_content` 行）

```json
{
  "chunk_id": "儿童情绪管理指南#0003",
  "content": "……",
  "title": "## 二、发脾气时的三步安抚法_1",
  "parent_title": "## 二、发脾气时的三步安抚法",
  "part": 1,
  "file_title": "儿童情绪管理指南",
  "article_title": "3-6岁孩子发脾气时，家长可以这样做",
  "author": "未知",
  "content_type": "育儿建议",
  "age_group": "3-6岁",
  "problem_type": "情绪管理",
  "scenario": "孩子一不顺心就哭闹打滚，家长不知如何安抚",
  "source_file": "儿童情绪管理指南.pdf",
  "source_path": "raw/9f1c2d3e4f5a6b7c/儿童情绪管理指南.pdf",
  "source_url": "",
  "dense_vector": [0.01, "…1024维"],
  "sparse_vector": {"12": 0.23, "108": 0.11}
}
```

### 4.4 Milvus 集合（与数据对象设计 §6 一致，实现时照抄）

- `parenting_chunks`：`chunk_id` VARCHAR(128) 主键，`auto_id=False`，其余字段/类型/长度/索引见数据对象设计 §6.1。
- `parenting_docs`：`doc_id` VARCHAR(1024) 主键（= `file_title`），`chunk_count` INT32，文档向量字段，见数据对象设计 §6.2。
- 幂等删除表达式：chunks 用 `file_title == "{escaped}"`，docs 用 `doc_id == "{escaped}"`。
- 写入前按 §4.2 上限截断。

### 4.5 MinIO 对象键

| 类型 | key | 写入节点 |
|---|---|---|
| 原始文件 | `raw/{task_id}/{source_file}` | `node_import_milvus` |
| 图片 | `images/{file_title}/{image_name}` | `node_md_img` |

bucket = `minio_config.bucket_name`（`.env` 的 `MINIO_BUCKET_NAME`，默认 `parenting-knowledge-files`，可复用旧 bucket）；`MINIO_IMG_DIR` 仅作为图片目录前缀配置（默认 `/images`，拼接时去首尾 `/`）。

### 4.6 内存任务状态

- 沿用 `utils/task_utils.py` 四个字典 + 常量 `TASK_STATUS_PENDING/PROCESSING/COMPLETED/FAILED`。
- `task_utils` 需补充：
  - `update_task_status(task_id, status, push_queue=False)`（旧已有）；
  - `set_task_result/get_task_result`（旧已有，error 用 key `"error"`）；
  - `get_task_meta(task_id)` / `set_task_meta(task_id, **fields)`：保存 `filename`、`created_at`、`updated_at`，供 `/status` 返回（旧项目没有，M1 新增）。
- `/status` 查不到 `task_id`（`status` 为空）→ HTTP 404 `{"error": "任务不存在或已过期"}`。

---

## 5. 接口设计

### 5.1 `GET /import` 与 `GET /import.html`

- 响应：`page/import.html`，`media_type="text/html"`，200。
- 两个路径都注册，避免只输 `/import.html` 或 `/import` 时 404。

### 5.2 `POST /upload`

- 请求：`Content-Type: multipart/form-data`，字段名 **`file`**（单个文件）。
- 成功 200：

```json
{"task_id": "9f1c2d3e4f5a6b7c", "filename": "儿童情绪管理指南.pdf", "status": "processing"}
```

- 错误：

| 场景 | HTTP | 响应 |
|---|---|---|
| 未传 file / 文件名为空 | 400 | `{"error": "请上传文件"}` |
| 扩展名不支持 | 400 | `{"error": "仅支持 PDF / MD / TXT 文件"}` |
| 文件为空 | 400 | `{"error": "文件内容为空"}` |
| 大小 > 50MB | 400 | `{"error": "文件超过 50MB 限制"}` |
| 落盘异常 | 500 | `{"error": "文件保存失败: ..."}` |

### 5.3 `GET /status/{task_id}`

- 成功 200：

```json
{
  "task_id": "9f1c2d3e4f5a6b7c",
  "filename": "儿童情绪管理指南.pdf",
  "status": "processing",
  "running_tasks": ["元数据抽取"],
  "done_tasks": ["开始上传文件", "检查文件", "PDF转Markdown", "图片摘要处理", "文档切分"],
  "error": "",
  "created_at": 1798459100.0,
  "updated_at": 1798459150.0
}
```

- 说明：`running_tasks` / `done_tasks` 返回中文名（`task_utils` 转换）；`error` 取 `get_task_result(task_id, "error", "")`；任务不存在 → 404 `{"error": "任务不存在或已过期"}`。

### 5.4 节点函数级接口（模块内）

| 接口 | 入参 | 出参 | 失败语义 |
|---|---|---|---|
| `node_entry(state)` | `ImportGraphState` | 同 state（更新分流字段） | `ValueError`（路径/扩展名） |
| `node_pdf_to_md(state)` | state | state（更新 `md_path`） | MinerU 配置/网络/轮询/解压异常 |
| `node_md_img(state)` | state | state（更新 `md_path`/`md_content`） | `md_path` 校验失败、VLM 配置缺失；单图失败跳过 |
| `node_document_split(state)` | state | state（更新 `chunks`） | `md_path`/内容缺失、空切片 |
| `node_metadata_extract(state)` | state | state（更新 `doc_metadata`/`chunks`） | `chunks`/`file_title` 缺失；LLM 失败走兜底 |
| `node_bge_embedding(state)` | state | state（更新向量、`embeddings_content`） | 空 chunks、模型/维度异常 |
| `node_import_milvus(state)` | state | state（更新 `doc_metadata`） | 空数据、Milvus/MinIO 异常 |

### 5.5 环境变量（`.env` / `.env.example`）

| 分类 | 变量 | 说明 |
|---|---|---|
| LLM/VL | `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`LLM_DEFAULT_MODEL`、`LLM_DEFAULT_TEMPERATURE`、`VL_MODEL` | 百炼 qwen-flash + qwen3-vl-plus（D1/D3） |
| MinerU | `MINERU_API_TOKEN`、`MINERU_BASE_URL` | PDF 解析 |
| MinIO | `MINIO_ENDPOINT`、`MINIO_ACCESS_KEY`、`MINIO_SECRET_KEY`、`MINIO_BUCKET_NAME`、`MINIO_IMG_DIR`（默认 `/images`）、`MINIO_SECURE` | 对象存储 |
| BGE-M3 | `BGE_M3_PATH`、`BGE_M3`、`BGE_DEVICE`、`BGE_FP16` | 本地 embedding |
| Milvus | `MILVUS_URL`、`CHUNKS_COLLECTION=parenting_chunks`、`DOCS_COLLECTION=parenting_docs` | 集合名（D5）；**不再使用 `ITEM_NAME_COLLECTION`**（`milvus_config.py` 同步删除该字段） |
| 日志 | `LOG_CONSOLE_ENABLE`、`LOG_CONSOLE_LEVEL`、`LOG_FILE_ENABLE`、`LOG_FILE_LEVEL`、`LOG_FILE_RETENTION` | 复用旧 logger |

---

## 6. 程序文件清单

> 新项目当前只有 `docs/` 与 `.claude/`，以下文件全部为「新增（从旧项目复制后按 SPEC 修改）」；标注「改」的为相对旧项目有修改的文件。

### 6.1 公共层（M0，随 M1 一并落地）

| 文件 | 动作 | 职责 |
|---|---|---|
| `common/config/lm_config.py` | 复制 | LLM/VL 配置（百炼） |
| `common/config/embedding_config.py` | 复制 | BGE-M3 本地配置 |
| `common/config/mineru_config.py` | 复制 | MinerU 配置 |
| `common/config/minio_config.py` | 复制 | MinIO 配置（含 `minio_img_dir`、`minio_secure`） |
| `common/config/milvus_config.py` | **改** | 字段改为 `milvus_url`、`chunks_collection=os.getenv("CHUNKS_COLLECTION")`、`docs_collection=os.getenv("DOCS_COLLECTION")`；删除 `item_name_collection` / `entity_name_collection` |
| `common/constants/__init__.py` | 新增 | 空包 |
| `common/constants/enums.py` | 新增 | 枚举元组 + `normalize_*` + `expand_filter_value` |
| `common/constants/schema_limits.py` | 新增 | 字段长度上限字典 + `truncate_field(value, field_name)` |
| `common/logging/logger.py` | 复制 | loguru 日志 + `node_log` / `step_log` |
| `common/prompt/image_summary.prompt` | 复制 | 图片摘要模板（占位符 `{root_folder}`、`{image_content[0]}`、`{image_content[1]}`） |
| `common/prompt/metadata_extract.prompt` | 新增 | 元数据抽取模板（见附录 A） |
| `utils/path_util.py` | 复制 | `PROJECT_ROOT`、`get_path_dir` |
| `utils/load_prompt.py` | 复制 | `load_prompt(name, **kwargs)` |
| `utils/escape_milvus_string_utils.py` | 复制 | `escape_milvus_string` |
| `utils/normalize_sparse_vector.py` | 复制 | 稀疏向量归一化（旧 embedding 内部可能已用） |
| `utils/task_utils.py` | **改** | 更新 `_NODE_NAME_TO_CN`；新增任务元信息 `set_task_meta/get_task_meta` |
| `utils/clients/milvus_utils.py` | 复制 | `get_milvus_client()`（M1 只需客户端；混合检索函数留给 M2） |
| `utils/clients/minio_utils.py` | 复制 | `get_minio_client()`（确保 bucket 存在） |
| `utils/lm/lm_utils.py` | 复制 | `get_llm_client(model=None, json_mode=False)` |
| `utils/lm/embedding_utils.py` | 复制 | `generate_embeddings(texts)`（BGE-M3 dense/sparse） |

### 6.2 导入模块（M1 核心）

| 文件 | 动作 | 职责 |
|---|---|---|
| `processor/import_processor/__init__.py` | 新增 | 空包 |
| `processor/import_processor/state.py` | **改** | 新 `ImportGraphState`（无 `item_name`，加 `doc_metadata`、`source_file`、`source_path`）+ 默认 state 工厂 |
| `processor/import_processor/main_graph.py` | **改** | 新图（`node_metadata_extract` 替换旧识别节点，`import_app`）+ `route_after_entry` |
| `processor/import_processor/nodes/__init__.py` | 新增 | 空包 |
| `processor/import_processor/nodes/node_entry.py` | **改** | 支持 `.md/.txt/.pdf`，初始化 `file_title/source_file/source_path/doc_metadata`，不支持抛 `ValueError` |
| `processor/import_processor/nodes/node_pdf_to_md.py` | 复制（小改） | MinerU 全流程；`state["md_path"]` 存 str |
| `processor/import_processor/nodes/node_md_img.py` | 复制（小改） | VLM 图片摘要 + MinIO 上传 + MD 替换；单图失败跳过 |
| `processor/import_processor/nodes/node_document_split.py` | **改** | 新增 `chunk_id` 生成与统一备份；空切片校验 |
| `processor/import_processor/nodes/node_metadata_extract.py` | 新增 | LLM 元数据抽取 + JSON 清洗 + 枚举归一化 + 回填 chunks |
| `processor/import_processor/nodes/node_bge_embedding.py` | **改** | 抽取文本改为 `article_title+content`；新增文档向量生成；不再依赖 `item_name` |
| `processor/import_processor/nodes/node_import_milvus.py` | **改** | 双集合建表/删旧/插入；raw 上传 MinIO；字段截断；不再只写 chunks |

### 6.3 接口与页面

| 文件 | 动作 | 职责 |
|---|---|---|
| `api/__init__.py` | 新增 | 空包 |
| `api/file_import_service.py` | **改** | `/import` + `/import.html`、`POST /upload`（单文件）、`GET /status/{task_id}`、`run_graph` |
| `page/import.html` | **改** | 适配单文件响应 `task_id` 与新的 `/status` 字段；展示节点中文进度与 error |
| `.env` | 用户维护 | 本地配置（不进 git） |
| `.env.example` | 新增 | 键名 + 示例值模板 |
| `pyproject.toml` / `uv.lock` | 新增 | 依赖声明（uv 管理；模型下载类依赖按需保留） |

### 6.4 依赖（`pyproject.toml` 最小集）

`fastapi`、`uvicorn`、`python-multipart`、`python-dotenv`、`requests`、`loguru`、`langchain`、`langchain-openai`、`langchain-text-splitters`、`langgraph`、`minio`、`pymilvus`、`flagembedding`、`torch`、`transformers`、`numpy`、`grandalf`（`print_ascii` 可选）。M2 需要再加 `pymongo`、`ragas`（可选）等。

---

## 7. 函数说明

| 文件 | 函数 | 入参 | 出参 | 异常 | 调用关系 |
|---|---|---|---|---|---|
| `api/file_import_service.py` | `to_import_page()` | — | `FileResponse` | 文件不存在 → 404 | 路由 `/import`、`/import.html` |
| | `validate_upload_file(filename, size)` | str, int | None | `ValueError` | `file_upload` 调用 |
| | `save_upload_file(file, task_id)` | `UploadFile`, str | `(Path, Path)` | IO 异常 | `file_upload` 调用 |
| | `run_graph(task_id, local_dir, local_file_path)` | str × 3 | None | 内部捕获全部异常 | BackgroundTasks |
| | `file_upload(file: UploadFile, background_tasks)` | 见左 | `UploadResponse` dict | 校验 `ValueError` → 400 | 路由 `POST /upload` |
| | `get_status(task_id)` | str | dict | 不存在 → 404 | 路由 `GET /status/{task_id}` |
| `state.py` | `create_import_default_state(**overrides)` | 任意覆盖 | `ImportGraphState` | — | `run_graph`、单测 |
| | `get_default_state()` | — | 新 state 深拷贝 | — | 备用 |
| `main_graph.py` | `route_after_entry(state)` | state | `"node_md_img"` / `"node_pdf_to_md"` | `ValueError`（无开关） | 条件边 |
| | `import_app`（模块级） | — | 编译后的 LangGraph 应用 | — | `run_graph` `invoke` |
| `node_entry.py` | `node_entry(state)` | state | state | `ValueError` | 图入口 |
| `node_pdf_to_md.py` | `step_1_validate_and_get_data(state)` | state | `(Path, Path)` | `ValueError` | `node_pdf_to_md` |
| | `step_2_upload_and_poll(pdf_path_obj)` | Path | str（zip_url） | `ValueError`/`RuntimeError`/`TimeoutError` | `node_pdf_to_md` |
| | `step_3_download_and_extract(zip_url, local_dir_obj, stem)` | str, Path, str | Path | `RuntimeError` | `node_pdf_to_md` |
| | `node_pdf_to_md(state)` | state | state | 透传子步骤异常 | 图节点 |
| `node_md_img.py` | `is_supported_image(filename)` | str | bool | — | `step_2_scan_images` |
| | `step_1_validate_and_get_data(state)` | state | `(md_content, md_path_obj, images_dir_obj)` | `ValueError`/`FileNotFoundError` | `node_md_img` |
| | `step_2_scan_images(md_content, images_dir_obj)` | str, Path | `list[(name, path, (pre,post))]` | — | `node_md_img` |
| | `step_3_image_summary(image_info_list, file_title)` | list, str | `{name: summary}` | 模型配置 `ValueError`；单图失败跳过 | `node_md_img` |
| | `step_4_upload_images_get_url(image_info_list, file_title)` | list, str | `{name: url}` | 单图失败跳过 | `node_md_img` |
| | `step_5_md_content_image_replace(md_content, summary_map, url_map)` | str, dict, dict | str | — | `node_md_img` |
| | `step_6_backup_new_md_content(md_content_new, md_path_obj)` | str, Path | str（新路径） | IO 异常 | `node_md_img` |
| | `node_md_img(state)` | state | state | 透传/单图跳过 | 图节点 |
| `node_document_split.py` | `step_1_validate_get_data(state)` | state | `(md_content, file_title, md_path)` | `ValueError` | `node_document_split` |
| | `step_2_split_document_by_title(md_content, file_title)` | str, str | `list[dict]` | `ValueError`（空结果） | `node_document_split` |
| | `_split_chunk_content(chunk)` | dict | `list[dict]` | — | `step_3` |
| | `_merge_chunk_content(refine_chunks)` | list | list | — | `step_3` |
| | `step_3_refine_split_and_merge_chunks(chunks)` | list | list | — | `node_document_split` |
| | `step_4_padding_chunks_metadata(chunks)` | list | None（原地改） | — | `node_document_split` |
| | `step_5_assign_chunk_ids_and_backup(chunks, md_path, file_title)` | list, Path, str | None | IO 异常 | `node_document_split` |
| | `node_document_split(state)` | state | state | 透传 | 图节点 |
| `node_metadata_extract.py` | `step_1_validate_and_get_data(state)` | state | `(chunks, file_title)` | `ValueError` | `node_metadata_extract` |
| | `build_context(chunks)` | list | str | — | `node_metadata_extract` |
| | `parse_metadata_json(raw)` | str | `dict \| None` | 不抛，失败返回 None | `call_llm_extract_metadata` |
| | `call_llm_extract_metadata(context, file_title)` | str, str | `dict \| None` | 不抛（LLM 异常/解析失败返回 None） | `node_metadata_extract` |
| | `normalize_metadata(raw, file_title, base_metadata)` | dict\|None, str, dict | dict | — | `node_metadata_extract` |
| | `backfill_metadata_to_chunks(chunks, metadata)` | list, dict | None（原地改） | — | `node_metadata_extract` |
| | `node_metadata_extract(state)` | state | state | `ValueError`（入参） | 图节点 |
| `node_bge_embedding.py` | `step_1_validate_and_get_data(state)` | state | list | `ValueError` | `node_bge_embedding` |
| | `build_chunk_embed_text(chunk)` | dict | str | — | `batch_generate_chunk_vectors` |
| | `build_doc_embed_text(metadata)` | dict | str | — | `generate_doc_vector` |
| | `batch_generate_chunk_vectors(chunks)` | list | None（原地改） | `ValueError`（维度） | `node_bge_embedding` |
| | `generate_doc_vector(metadata)` | dict | None（原地改） | 推理异常 | `node_bge_embedding` |
| | `node_bge_embedding(state)` | state | state | 透传 | 图节点 |
| `node_import_milvus.py` | `step_1_validate_and_get_data(state)` | state | `(embeddings_content, metadata)` | `ValueError` | `node_import_milvus` |
| | `ensure_chunks_collection()` | — | None | Milvus 异常 | `node_import_milvus` |
| | `ensure_docs_collection()` | — | None | Milvus 异常 | `node_import_milvus` |
| | `upload_raw_file_to_minio(state)` | state | str（MinIO key 或原值） | 内部捕获，不抛 | `node_import_milvus` |
| | `prepare_chunk_rows(chunks, metadata)` | list, dict | `list[dict]` | `ValueError` | `node_import_milvus` |
| | `prepare_doc_row(metadata, chunks)` | dict, list | dict | `ValueError` | `node_import_milvus` |
| | `insert_chunks(rows, file_title)` | list, str | None | Milvus 异常 | `node_import_milvus` |
| | `insert_doc(row, doc_id)` | dict, str | None | Milvus 异常 | `node_import_milvus` |
| | `node_import_milvus(state)` | state | state | 透传 | 图节点 |
| `common/constants/enums.py` | `normalize_content_type(value)` | str\|None | str | — | `normalize_metadata` |
| | `normalize_age_group(value)` | str\|None | str | — | `normalize_metadata` |
| | `normalize_problem_type(value)` | str\|None | str | — | `normalize_metadata` |
| | `expand_filter_value(value)` | str | `list[str]` | — | M2 用（M1 单测） |
| `common/constants/schema_limits.py` | `truncate_field(value, field_name)` | str\|None, str | str | — | `node_import_milvus` |
| `utils/task_utils.py` | `set_task_meta(task_id, **fields)` / `get_task_meta(task_id)` | str, 任意 / str | None / dict | — | `file_import_service` |

---

## 8. 伪代码

### 8.1 `POST /upload` + `run_graph`

```text
async def file_upload(file, background_tasks):
    data = await file.read()
    try: validate_upload_file(file.filename, len(data))
    except ValueError as e: return JSONResponse(400, {"error": str(e)})
    task_id = uuid4().hex[:16]
    safe_name = Path(file.filename).name
    add_running_task(task_id, "upload_file")
    local_dir, local_file_path = save_bytes(task_id, safe_name, data)   # output/YYYYMMDD/task_id/name
    add_done_task(task_id, "upload_file")
    set_task_meta(task_id, filename=safe_name, created_at=now(), updated_at=now())
    update_task_status(task_id, TASK_STATUS_PROCESSING)
    background_tasks.add_task(run_graph, task_id, str(local_dir), str(local_file_path))
    return {"task_id": task_id, "filename": safe_name, "status": "processing"}

def run_graph(task_id, local_dir, local_file_path):
    try:
        update_task_status(task_id, TASK_STATUS_PROCESSING); touch updated_at
        state = create_import_default_state(task_id=task_id, local_dir=local_dir, local_file_path=local_file_path)
        import_app.invoke(state)
        update_task_status(task_id, TASK_STATUS_COMPLETED)
    except Exception as e:
        update_task_status(task_id, TASK_STATUS_FAILED)
        set_task_result(task_id, "error", str(e))
        logger.error(f"[{task_id}] import failed: {e}", exc_info=True)
```

### 8.2 `node_entry`

```text
@node_log("node_entry")
def node_entry(state):
    add_running_task(task_id, "node_entry")
    path = Path(state["local_file_path"])
    if not state.get("local_file_path"): raise ValueError("local_file_path 为空")
    if not path.is_file(): raise ValueError(f"文件不存在: {path}")
    ext = path.suffix.lower()
    if ext in (".md", ".txt"):
        state["md_path"] = str(path); state["pdf_path"] = ""
        state["is_md_read_enabled"] = True; state["is_pdf_read_enabled"] = False
    elif ext == ".pdf":
        state["pdf_path"] = str(path); state["md_path"] = ""
        state["is_pdf_read_enabled"] = True; state["is_md_read_enabled"] = False
    else:
        raise ValueError(f"不支持的文件类型: {ext}")
    file_title = path.stem or state["task_id"]
    source_path = safe_relative_to_project(path)
    base = {"file_title": file_title, "article_title": file_title, "author": "未知",
            "content_type": "其他", "age_group": "其他", "problem_type": "其他",
            "scenario": "", "source_file": path.name, "source_path": source_path, "source_url": ""}
    state.update(file_title=file_title, source_file=path.name, source_path=source_path, doc_metadata=base)
    add_done_task(task_id, "node_entry")
    return state
```

### 8.3 `node_metadata_extract`

```text
def parse_metadata_json(raw):
    text = raw.strip()
    text = strip_markdown_fences(text)          # 去掉 ```json / ```
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end < start: return None
    try: return json.loads(text[start:end+1])
    except Exception: return None

def call_llm_extract_metadata(context, file_title):
    prompt_text = load_prompt("metadata_extract", file_title=file_title, context=context)
    try:
        raw = (llm | StrOutputParser()).invoke([HumanMessage(content=prompt_text)])
        parsed = parse_metadata_json(raw)
        if parsed is not None: return parsed
        # 重试一次
        retry_prompt = prompt_text + "\n注意：只输出 JSON 对象，不要输出 Markdown 代码块或解释文字。"
        raw = (llm | StrOutputParser()).invoke([HumanMessage(content=retry_prompt)])
        return parse_metadata_json(raw)
    except Exception as e:
        logger.warning(f"metadata extract LLM failed: {e}", exc_info=True)
        return None

def node_metadata_extract(state):
    add_running_task(task_id, "node_metadata_extract")
    chunks, file_title = step_1_validate_and_get_data(state)
    context = build_context(chunks[:5], max_chars=3000)
    raw = call_llm_extract_metadata(context, file_title)
    if raw is None: logger.warning("元数据抽取失败，使用兜底元数据")
    metadata = normalize_metadata(raw, file_title, state.get("doc_metadata", {}))
    backfill_metadata_to_chunks(chunks, metadata)
    state["doc_metadata"] = metadata; state["chunks"] = chunks
    add_done_task(task_id, "node_metadata_extract")
    return state
```

### 8.4 `node_bge_embedding`

```text
def node_bge_embedding(state):
    add_running_task(task_id, "node_bge_embedding")
    chunks = step_1_validate_and_get_data(state)
    for i in range(0, len(chunks), 5):
        batch = chunks[i:i+5]
        texts = [f"{c.get('article_title','')}\n{c['content']}" for c in batch]
        result = generate_embeddings(texts)
        for j, c in enumerate(batch):
            c["dense_vector"] = result["dense"][j]
            c["sparse_vector"] = to_int_key_dict(result["sparse"][j])
            if len(c["dense_vector"]) != 1024: raise ValueError("dense 维度不是 1024")
    meta = state["doc_metadata"]
    doc_text = (meta.get("article_title","") + "\n" + meta.get("scenario","")).strip()
    doc_res = generate_embeddings([doc_text])
    meta["dense_vector"] = doc_res["dense"][0]; meta["sparse_vector"] = to_int_key_dict(doc_res["sparse"][0])
    state["doc_metadata"] = meta; state["embeddings_content"] = chunks
    add_done_task(task_id, "node_bge_embedding")
    return state
```

### 8.5 `node_import_milvus`

```text
def node_import_milvus(state):
    add_running_task(task_id, "node_import_milvus")
    rows, meta = step_1_validate_and_get_data(state)       # rows = embeddings_content
    ensure_chunks_collection(); ensure_docs_collection()
    source_path = upload_raw_file_to_minio(state)           # raw/{task_id}/{source_file}；失败返回原值
    meta["source_path"] = source_path
    for r in rows: r["source_path"] = source_path
    chunk_rows = prepare_chunk_rows(rows, meta)             # 逐字段 truncate_field；不含向量以外多余字段
    doc_row = prepare_doc_row(meta, rows)                   # chunk_count = len(rows)
    # 幂等：先删后插
    escaped = escape_milvus_string(meta["file_title"])
    client.delete(chunks_collection, filter=f'file_title == "{escaped}"')
    for batch in chunks(chunk_rows, 100):
        client.insert(chunks_collection, data=batch)
    client.delete(docs_collection, filter=f'doc_id == "{escaped}"')
    client.insert(docs_collection, data=[doc_row])
    state["doc_metadata"] = meta
    add_done_task(task_id, "node_import_milvus")
    return state
```

### 8.6 `node_md_img` 主流程

```text
def node_md_img(state):
    add_running_task(task_id, "node_md_img")
    md_content, md_path_obj, images_dir = step_1_validate_and_get_data(state)
    if (not images_dir.is_dir()) or no_files(images_dir):
        add_done_task(task_id, "node_md_img"); return state
    infos = step_2_scan_images(md_content, images_dir)
    if not infos: add_done_task(task_id, "node_md_img"); return state
    summary_map = step_3_image_summary(infos, state["file_title"])   # 单图失败跳过
    if not summary_map: add_done_task(task_id, "node_md_img"); return state
    url_map = step_4_upload_images_get_url(infos, state["file_title"])  # 单图失败跳过
    new_content = step_5_md_content_image_replace(md_content, summary_map, url_map)
    new_md_path = step_6_backup_new_md_content(new_content, md_path_obj)
    state["md_path"] = new_md_path; state["md_content"] = new_content
    add_done_task(task_id, "node_md_img"); return state
```

### 8.7 `node_document_split` 关键点

```text
def step_5_assign_chunk_ids_and_backup(chunks, md_path, file_title):
    for seq, chunk in enumerate(chunks):
        chunk["file_title"] = file_title
        chunk["chunk_id"] = f"{file_title}#{seq:04d}"
    backup_path = md_path.with_name(md_path.stem + ".json")
    backup_path.write_text(json.dumps(chunks, ensure_ascii=False, indent=4), encoding="utf-8")
```

（标题栈切分、递归切分、短块合并逻辑照旧项目实现，仅按 §3.5 修改 `chunk_id` 与空结果校验。）

---

## 9. 验收用例

> 运行方式：项目根目录 `uv run .venv/Scripts/python.exe api/file_import_service.py`（8000）。以下 `curl` 在 Git Bash 执行；查库用 `.venv/Scripts/python.exe -c "..."`。

### 用例 1（正常）：上传育儿 MD，完整走通导入

- **准备**：`doc/` 下放一篇带标题的育儿 Markdown（如 `儿童情绪管理.md`），含二级/三级标题、正文 > 1200 字，无图片。
- **操作**：
  ```bash
  curl -s -X POST http://127.0.0.1:8000/upload -F "file=@doc/儿童情绪管理.md"
  # 返回 {"task_id": "xxxx", "filename": "儿童情绪管理.md", "status": "processing"}
  curl -s http://127.0.0.1:8000/status/<task_id>
  ```
- **期望**：
  1. `/status` 最终 `status == "completed"`、`error == ""`、`done_tasks` 依次包含 `开始上传文件`、`检查文件`、`图片摘要处理`、`文档切分`、`元数据抽取`、`向量生成`、`导入向量库`。
  2. 日志出现 `元数据抽取完成`、`向集合 parenting_chunks 插入 n 条`、`向集合 parenting_docs 插入 1 条`。
  3. 查库：`parenting_chunks` 中 `file_title == "儿童情绪管理"` 的行数 = 日志 n；每行 `chunk_id` 形如 `儿童情绪管理#0000`，`content_type`/`age_group`/`problem_type` 都在合法枚举内，`article_title` 非空，`source_path` 为 `raw/{task_id}/儿童情绪管理.md`；`parenting_docs` 中 `doc_id == "儿童情绪管理"` 恰好 1 行且 `chunk_count == n`。
  4. 查 MinIO：bucket 下存在 `raw/{task_id}/儿童情绪管理.md`。
- **验证命令**（示例）：
  ```bash
  .venv/Scripts/python.exe -c "
  from utils.clients.milvus_utils import get_milvus_client
  c = get_milvus_client()
  rows = c.query('parenting_chunks', filter='file_title == \"儿童情绪管理\"', output_fields=['chunk_id','article_title','content_type','age_group','problem_type','source_path'])
  print(len(rows), rows[:2])
  print(c.query('parenting_docs', filter='doc_id == \"儿童情绪管理\"', output_fields=['doc_id','chunk_count']))
  "
  ```

### 用例 2（正常）：上传带图片的 PDF，验证 VLM 图片摘要与 MinIO

- **准备**：一页含 1 张图的育儿 PDF（如 `doc/测试带图.pdf`）。
- **操作**：`POST /upload` 上传 → 轮询 `/status`。
- **期望**：
  1. `status == "completed"`；`done_tasks` 含 `PDF转Markdown`、`图片摘要处理`。
  2. 日志出现 `完成:<图片名>的视觉识别` 与图片上传 MinIO 成功；`output/{日期}/{task_id}/{stem}/` 下生成 `{stem}_new.md`，其中图片链接变为 `![摘要](http://.../images/{file_title}/{image_name})` 或带摘要的 alt。
  3. `parenting_chunks` 中对应切片 `content` 含图片摘要文本；MinIO 存在 `images/{file_title}/{image_name}`。
- **验证**：`/status` + 查看 `_new.md` + `ls output/{日期}/{task_id}/` + 查 Milvus 切片内容。

### 用例 3（正常/幂等）：同一文件重复上传

- **操作**：对用例 1 的文件连续上传两次（可修改内容后再次上传），第二次完成后查库。
- **期望**：`parenting_chunks` 中该 `file_title` 的行数 = 第二次切分数（不累加、无重复 `chunk_id`）；`parenting_docs` 中 `doc_id` 仍只有 1 行；MinIO `images/{file_title}/` 下无旧残留（如 PDF 带图）。
- **验证**：`c.query(..., output_fields=['count(*)'])` 对比两次数量；`parenting_docs` 计数。

### 用例 4（异常）：不支持的文件类型 / 空文件

- **操作**：
  ```bash
  echo "x" > /tmp/a.docx
  curl -i -s -X POST http://127.0.0.1:8000/upload -F "file=@/tmp/a.docx"
  : > /tmp/empty.md
  curl -i -s -X POST http://127.0.0.1:8000/upload -F "file=@/tmp/empty.md"
  ```
- **期望**：两次都返回 HTTP 400，body 为 `{"error": "仅支持 PDF / MD / TXT 文件"}` / `{"error": "文件内容为空"}`；不产生新任务；服务继续可用（再上传正常文件仍成功）。

### 用例 5（异常兜底）：元数据抽取返回非法枚举/非法 JSON

- **操作**：临时把 `metadata_extract.prompt` 改坏（或在单测中 mock `call_llm_extract_metadata` 返回 `{"content_type":"乱写","age_group":None,"problem_type":"xx","author":""}` 与 `None` 两种情况）后跑 `node_metadata_extract` 单测 / 重新上传。
- **期望**：
  - 非法枚举分别归一为 `content_type="其他"`、`age_group="其他"`、`problem_type="其他"`；
  - `author` 空 → `"未知"`；`article_title` 空 → `file_title`；
  - LLM 返回 `None`（非法 JSON）→ 日志 warning，仍产出兜底 `doc_metadata`，任务继续完成；不抛异常。
- **验证**：单测打印 `state["doc_metadata"]`；或重新上传后查 `parenting_docs` 字段值均合法。

### 用例 6（异常）：任务查询不存在

- **操作**：`curl -i -s http://127.0.0.1:8000/status/not_exist_id`
- **期望**：HTTP 404，`{"error": "任务不存在或已过期"}`。

### 用例 7（页面）：导入页访问

- **操作**：浏览器打开 `http://127.0.0.1:8000/import` 与 `http://127.0.0.1:8000/import.html`。
- **期望**：都返回 200，`Content-Type: text/html`，页面可上传单文件并轮询展示 `running_tasks` / `done_tasks` / `error`。

---

## 10. 已确认问题（审核结论）

> 2026-12-28 审核：Q1–Q7 全部采用，登记为 `docs/00-决策记录.md` D11。

| # | 问题 | 审核结论 |
|---|---|---|
| Q1 | `.txt` 按 MD 链路处理（无标题时整篇按 `file_title` 切分） | 采用 |
| Q2 | `POST /upload` 单文件字段 `file`（不做多文件批量） | 采用（与数据对象设计 §13.1 一致） |
| Q3 | 原始文件上传 MinIO 放在 `node_import_milvus`（不在 API 层），上传失败只告警不阻断入库 | 采用 |
| Q4 | `node_md_img` 单张图片 VLM 失败 → 跳过该图、保留原文图片链接，不使整个任务失败；VLM 模型未配置 → 任务失败 | 采用 |
| Q5 | 元数据抽取 LLM 失败/非法 JSON → 重试 1 次后走兜底元数据，不使任务失败 | 采用 |
| Q6 | chunk 向量文本 = `article_title + "\n" + content`；文档向量文本 = `article_title + "\n" + scenario` | 采用 |
| Q7 | `metadata_extract.prompt` 文案采用附录 A 初稿 | 采用（按附录 A 文案落地） |

---

## 附录 A：`common/prompt/metadata_extract.prompt` 初稿

```text
请阅读以下育儿文档信息，抽取文档级元数据，只输出一个 JSON 对象，不要输出解释、Markdown 代码块或其他文字。

文件名：{file_title}

正文片段：
{context}

输出 JSON 字段要求：
- article_title：文章标题，概括文档主题，不超过 30 字；无法确定则返回空字符串 ""。
- author：作者或机构名；仅当正文中明确出现时填写，否则返回 ""。
- content_type：内容类型，必须从 ["育儿建议","专家文章","亲子案例","沟通话术","知识科普","其他"] 中选一个；无法归类选 "其他"。
- age_group：适用年龄段，必须从 ["0-3岁","3-6岁","6-12岁","12+岁","通用","其他"] 中选一个；明确适用于多个年龄段选 "通用"；无法判断选 "其他"。
- problem_type：问题类型，必须从 ["情绪管理","行为引导","学习能力","社交能力","亲子沟通","通用","其他"] 中选一个；涉及多个类型或综合内容选 "通用"；无法判断选 "其他"。
- scenario：一句话场景描述（孩子的年龄/表现/家长的困扰），不超过 60 字；没有则返回 ""。

输出示例：
{"article_title":"3-6岁孩子发脾气时，家长可以这样做","author":"","content_type":"育儿建议","age_group":"3-6岁","problem_type":"情绪管理","scenario":"孩子一不顺心就哭闹打滚，家长不知如何安抚"}
```

`common/prompt/image_summary.prompt` 直接复用旧项目（占位符 `{root_folder}`、`{image_content[0]}`、`{image_content[1]}`）：

```text
这是“{root_folder}”文件中的一张图片，图片上文部分为“{image_content[0]}”，
下文部分为“{image_content[1]}”，请用中文简要总结这张图片的内容，用于 Markdown 图片标题不要包含"图片标题"这个几个字符，控制在50字以内。
```

---

## 附录 B：给 Claude Code 的实施指令（可直接粘贴到 Claude Code）

> 使用前确认：项目脚手架已在项目根目录 `D:\Project\project_02\parenting_brain`，`docs/requirements/需求说明.md` 已放好，阶段 2.5 环境部署冒烟已通过；Claude Code + DeepSeek 已按《使用指南》§1 配好。进入项目根后用 plan 模式先读文档再动手。

```text
请先阅读以下文档，再开始实现 M1 内容导入链路：
1. .claude/skills/dev-conventions/SKILL.md（开发规范，必须遵守）
2. docs/01-概要设计总纲.md（v1.0 已审核）
3. docs/02-数据对象设计.md（v1.0 已审核）
4. docs/03-SPEC-M1-内容导入链路.md（本次实现依据，含文件清单/函数说明/伪代码/验收用例）
5. 参照旧项目只读代码：D:\Project\project_01\shopkeeper_brain（可复制改动，不要改旧项目）

本次只实现 M1：common 公共层 + processor/import_processor + api/file_import_service.py + page/import.html + .env.example/pyproject.toml。
严格按 SPEC §6 文件清单和 §7 函数说明实现，不写 M2 检索节点、不写 content.html、不做登录/任务持久化。
实现顺序：
1) 先落地 common/constants、config、logger、utils 等 M0 公共层；
2) 再实现 state.py / main_graph.py / 各 nodes；
3) 再实现 api/file_import_service.py 与 page/import.html；
4) 最后按 SPEC §9 验收用例自测（至少用例 1、3、4、6），把每个用例结果记录到 docs/03-SPEC-M1-内容导入链路.md 的「验收记录」小节。
要求：
- 字段名、枚举、集合名（parenting_chunks / parenting_docs）、MinIO key 必须与数据对象设计和 SPEC 一致；
- 每个节点 @node_log + 7 步 TODO，子步骤 @step_log；禁止 print；
- 完成后运行 python -m py_compile 检查所有新增文件，列出修改/新增文件清单与验收结果；
- 不确定的地方先问我，不要擅自改 docs/ 下已审核文档。
```

---

## 验收记录（实现后回填）

> 回填规则：Claude Code 每跑完一条用例，把结果、证据摘要（日志/输出/查询结果）和日期填入下表；7 条全部通过后，再更新 `docs/00-决策记录.md` 并沉淀 `spec-writer` / `dev-conventions` skill。

| 用例 | 结果（通过/失败） | 证据（日志/输出摘要） | 日期 |
|---|---|---|---|
| 用例 1 | 通过 | 使用 `doc/育儿建议/孩子发脾气时的家庭应对方法.md`（Python requests 传 Unicode 文件名）：`status=completed`、`done_tasks` 7 项顺序正确；`parenting_chunks` 9 条且 `chunk_id` 唯一、`parenting_docs` 1 条且 `chunk_count=9`；枚举均合法、`source_path=raw/d08351798ba74819/孩子发脾气时的家庭应对方法.md`；MinIO raw 对象存在；日志含 `元数据抽取完成`、`向集合 parenting_chunks 插入 9 条`、`向集合 parenting_docs 插入 1 条`。注：Windows `curl -F` 传中文文件名会乱码，改用 Python requests 验收。 | 2026-12-28 |
| 用例 2 | 通过 | 2026-12-29 补跑：`doc/儿童性格心理学.pdf` 共 300 页超 MinerU 上限（`number of pages exceeds limit (200 pages)`），改用节选 `doc/儿童性格心理学_节选.pdf`（第 24–29 页共 6 页、含 2 张图，task_id=460b1734903849c6）；`/status` status=completed，done_tasks 含 `PDF转Markdown`、`图片摘要处理`（全程 61s）；日志 `完成:4472e637….jpg的视觉识别，摘要长度=50`、`完成:61474ea1….jpg的视觉识别，摘要长度=39`、`图片上传 MinIO 成功` ×2、`Markdown 图片替换完成` ×2；`_new.md` 中 2 处图片链接已替换为 `![中文摘要](http://192.168.74.129:9000/knowledge-base-files/images/儿童性格心理学_节选/<hash>.jpg)`；Milvus `parenting_chunks` 该 file_title 共 6 条，其中 `#0000`、`#0005` 的 content 含图片摘要文本；`parenting_docs` 1 条 `doc_id=儿童性格心理学_节选`（article_title=思考型性格的“蓝色孩子”如是说、content_type=知识科普、age_group=通用、problem_type=通用、author=未知、chunk_count=6）；MinIO `images/儿童性格心理学_节选/` 下 2 个 jpg（59558 / 65634 字节） | 2026-12-29 |
| 用例 3 | 通过 | 同一文件重复上传后 `parenting_chunks` 仍 9 条、无重复 `chunk_id`；`parenting_docs` 仍 1 条；`source_path` 更新为 `raw/66319eddc1544f49/孩子发脾气时的家庭应对方法.md`。 | 2026-12-28 |
| 用例 4 | 通过 | `a.docx` → HTTP 400 `仅支持 PDF / MD / TXT 文件`；`empty.md` → HTTP 400 `文件内容为空`；未传文件 → HTTP 400 `请上传文件`；随后 `/import` 仍返回 200，再次上传正常 MD 返回 200 且任务 `completed`（task_id=`67a8a5850c004d01`）。 | 2026-12-28 |
| 用例 5 | 部分验证（mock） | mock `call_llm_extract_metadata` 返回非法枚举与 `None`：三枚举分别归一为 `其他`、`author=未知`、`article_title=file_title`、来源字段保留，节点不抛异常；仅验证节点分支，未验证真实 LLM 返回非法 JSON 的端到端路径。 | 2026-12-28 |
| 用例 6 | 通过 | `GET /status/not_exist_id` → HTTP 404，`{"error": "任务不存在或已过期"}`。 | 2026-12-28 |
| 用例 7 | 通过 | `GET /import` 与 `GET /import.html` 均返回 HTTP 200，`Content-Type: text/html; charset=utf-8`。 | 2026-12-28 |
