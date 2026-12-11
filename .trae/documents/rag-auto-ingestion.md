# RAG 自动接入资讯与研报（无感知投研知识库）

## 一、目标与范围

当前 RAG 只有 `ingest_text()` 这个底层函数，用户必须先自行导入文档（README 284 行也明确写出这一限制）。本次改造让「数据层抓取到的资讯 / 研报」在抓取成功后自动进入 Chroma 索引，并支持启动时回填 SQLite 中已有的历史行，使 `search_docs` 无需任何人工导入即可检索到真实投研材料。

范围（已与用户确认）：

- 内容：新闻 = 标题 + 来源 + 发布时间 + 标的 + 摘要；研报 = 标题 + 机构 + 评级 + 发布日 + 标的 + EPS/PE 预测 + 来源。**不新增正文抓取**。
- 时机：数据层抓取成功即**同步**入库（失败不影响数据返回）；应用启动时后台线程**一次性回填**历史行。
- 结果结构：扩展 `DocHit`，增加 `kind / symbol / url / published_at` 可选字段，research 证据可标注「资讯 / 研报」。

不在范围内：抓取研报正文/PDF、按 retention 清理 Chroma 旧文档、新增面向用户的导入命令或工具。

## 二、现状分析

| 模块 | 文件 | 现状 |
| --- | --- | --- |
| RAG 索引 | `src/app/services/rag.py` | `ChromaIndex.ingest_text(document_name, text, chunk_size=500, overlap=50)`（L148-189）删除同名文档后切片、embedding、写 Chroma；metadata 只有 `document_name/chunk_index`；`search()` 返回 `DocHit(document_name, chunk, score)`；`get_index()` 单例无锁 |
| RAG 工具 | `src/app/tools/rag.py` | `search_docs` 只调用 `rag_service.search()` |
| 检索结果 | `src/app/models/tool_schemas.py` L198-210 | `DocQuery / DocHit / DocSearchResult` |
| 资讯 / 研报抓取 | `src/app/data/service.py` L905-1019 / L1061-1196 | `get_news()`、`search_reports()` 命中缓存直接返回；未命中时按 provider 链抓取 → `self.store.upsert_news(rows)` / `upsert_reports(rows)` → 返回 Pydantic 结果 |
| 持久化 | `src/app/data/store.py` L506-608 | `news` / `reports` 表 upsert 与查询；`query_news(symbol, keyword, since, limit)`，`query_reports(symbol, since, limit)`（必须带 symbol） |
| 数据结构 | `src/app/data/store.py` L94-118 | `NewsRow`、`ReportRow`（含 id/title/summary/url/source/published_at、org/rating/eps/pe 等） |
| 消费方 | `src/app/nodes/research.py` L146-153 | 每次 research 都用用户输入调用 `search_docs`，命中转成 `Evidence`；`Evidence` 只有 `source/fetched_at/snippet/confidence` |
| 入口 | `src/app/api/server.py`、`src/ui/app.py` L940-944、`src/app/main.py` | FastAPI 只有 `/runs`；Streamlit 在 `_get_graph` 初始化 DB |
| 配置 | `src/app/config.py`、`.env.example` | 已有 `embedding_provider/embedding_model/chroma_dir` |
| 测试 | `tests/test_research.py` L113-130 | 断言 `set(hit.model_dump()) == {"document_name","chunk","score"}`，扩展字段后需同步修改 |

关键事实：

1. `NewsSnapshot.summary` 来自东财 `content`（最长 2000 字），`ReportSnapshot` 无正文——所以文档就是元数据拼接，属于「短文档」，通常 1-2 个 chunk。
2. `get_news` / `search_reports` 在缓存命中时不会触发 provider 抓取，也就无需重复入库；入库只发生在真正抓到新数据的路径上。
3. 现有测试大量直接构造 `MarketDataService(...)`，若默认开启入库会写入真实 `data/chroma` 并可能触发模型下载，因此必须用注入方式让测试默认不写 Chroma。

## 三、总体方案

```
get_news / search_reports
        │ provider 抓取成功
        ▼
MarketDataService.store.upsert_news / upsert_reports   （原有逻辑不变）
        │ 注入的 document_ingestor("news"|"reports", rows)
        ▼
services/rag_pipeline.py
  ├─ news_document(row)  / report_document(row)   → (document_name, text)
  ├─ ingest_documents(kind, rows)                 → 同步写 Chroma，异常只记录日志
  └─ ensure_backfill_started()                    → 启动时后台线程回填最近 N 条历史
        ▼
services/rag.py  ChromaIndex.ingest_text(..., kind, symbol, url, published_at)
        │ 按 content_hash 判重，未变化直接跳过
        ▼
search_docs → DocHit(..., kind/symbol/url/published_at) → research 证据
```

文档命名约定（同时保证幂等与可区分）：

- 资讯：`news:{row.id}`（东财 id 已稳定，如 `em-news-xxx`）
- 研报：`report:{row.id}`（如 `em-report-{infoCode}`）
- 手工导入保持原样，`kind="manual"`

## 四、详细改动

### 1. `src/app/services/rag.py`（改）

**为什么**：让索引层支持文档元数据、按内容判重、并发安全。

**怎么做**：

- `ingest_text` 增加仅关键字参数：

```python
def ingest_text(
    self,
    document_name: str,
    text: str,
    *,
    kind: str = "manual",
    symbol: str | None = None,
    url: str | None = None,
    published_at: datetime | None = None,
    chunk_size: int = 500,
    overlap: int = 50,
) -> int:
```

  - 先计算 `digest = hashlib.sha256(text.encode("utf-8")).hexdigest()`；
  - 在新增的 `self._write_lock`（`threading.Lock`）内，先 `self._collection.get(where={"document_name": document_name}, include=["metadatas"])`，若所有 chunk 的 `content_hash` 都等于 `digest`，直接 `return 0`（未变化不重复 embedding）；
  - 否则沿用「delete where document_name → 切分 → embedding → add」流程；
  - metadata 增加 `kind / content_hash`，`symbol / url / published_at` 仅在非空时写入（**Chroma metadata 不允许 None 值**），`published_at` 用 ISO 字符串；
  - embedding 失败时仍写占位向量（保持现有关键词降级能力）。
- 新增私有 `_hit_from(metadata, chunk, score) -> DocHit`，供向量检索与关键词检索共用：解析 `kind/symbol/url`，`published_at` 用 `datetime.fromisoformat` 并 `try/except` 容错。
- `_keyword_search` 与 `search` 都改用 `_hit_from`。
- `get_index()` 用模块级 `threading.Lock` 保护单例初始化。
- `add_documents` 保持，透传新参数可不做。

### 2. `src/app/services/rag_pipeline.py`（新增）

**为什么**：把「业务行 → 文档文本」的映射、同步入库、启动回填集中在一处，避免污染数据层与检索层。

**怎么做**：

```python
NEWS_KIND = "news"
REPORT_KIND = "report"
_NEWS_LABEL = "资讯"
_REPORT_LABEL = "研报"

def news_document(row: NewsRow) -> tuple[str, str]:
    name = f"news:{row.id}"
    lines = [f"【资讯】{row.title}", f"来源：{row.source}"]
    if row.published_at: lines.append(f"发布时间：{row.published_at.isoformat()}")
    if row.symbol: lines.append(f"相关标的：{row.symbol}")
    if row.summary: lines.append(f"摘要：{row.summary}")
    return name, "\n".join(lines)

def report_document(row: ReportRow) -> tuple[str, str]:
    name = f"report:{row.id}"
    lines = [f"【研报】{row.title}", f"标的：{row.symbol}"]
    if row.org: lines.append(f"机构：{row.org}")
    if row.rating: lines.append(f"评级：{row.rating}")
    if row.publish_date: lines.append(f"发布日期：{row.publish_date.isoformat()}")
    if row.eps_forecast: lines.append(f"EPS 预测：{row.eps_forecast}")
    if row.pe_forecast: lines.append(f"PE 预测：{row.pe_forecast}")
    lines.append(f"来源：{row.source}")
    return name, "\n".join(lines)
```

- `ingest_news_rows(rows) -> int` / `ingest_reports(rows) -> int`：逐条调用 `rag.get_index().ingest_text(...)`，单条异常 `logger.warning` 后继续，返回写入 chunk 数。
- `ingest_documents(kind: str, rows: list) -> int`：按 kind 分发，未知 kind 返回 0。作为注入给数据层的回调。
- `ensure_backfill_started() -> None`：模块级 `_lock` + `_started` 标志，首次调用时启动 daemon 线程执行 `backfill_documents()`；重复调用无副作用。
- `backfill_documents() -> dict[str, int]`：
  - `settings.rag_auto_ingest` 为假直接返回空；
  - 独立打开 `MarketStore(settings.market_db_path)` 并 `init_schema()`，`try/finally` 关闭；
  - `store.query_news(limit=settings.rag_backfill_limit)` + 新增的 `store.query_recent_reports(limit=...)`；
  - 复用 `ingest_documents`，整体异常只记录日志，不阻塞进程。

### 3. `src/app/models/tool_schemas.py`（改）

```python
class DocHit(BaseModel):
    document_name: str
    chunk: str
    score: float = Field(ge=0.0, le=1.0)
    kind: str | None = None
    symbol: str | None = None
    url: str | None = None
    published_at: datetime | None = None
```

（确认文件已 `from datetime import date, datetime`，若无则补 `datetime`。）

### 4. `src/app/data/service.py`（改）

**为什么**：抓取成功是唯一可靠的「文档产生点」，在这里接入可覆盖 query / research 两个分支，无需改节点。

**怎么做**：

- 头部定义 `DocumentIngestor = Callable[[str, list[Any]], int]`。
- `MarketDataService.__init__` 增加仅关键字参数 `document_ingestor: DocumentIngestor | None = None`，保存为 `self._document_ingestor`。
- 新增私有方法：

```python
def _ingest_documents(self, kind: str, rows: list[Any]) -> None:
    if self._document_ingestor is None or not rows:
        return
    try:
        self._document_ingestor(kind, rows)
    except Exception:  # pragma: no cover - 入库失败不影响数据返回
        logger.warning("rag ingestion failed for %s", kind, exc_info=True)
```

  文件顶部补 `logging` 与 `logger`（当前未见 logger，需确认）。
- `get_news()` 中 `self.store.upsert_news(rows)` 之后调用 `self._ingest_documents("news", rows)`；`search_reports()` 中 `upsert_reports(rows)` 之后调用 `self._ingest_documents("reports", rows)`。仅在这两处真实抓取成功分支调用，缓存命中分支不调用。
- `get_market_service()` 构造时注入：`from ..services.rag_pipeline import ingest_documents`（函数内局部 import 避免模块级耦合）→ `MarketDataService(document_ingestor=ingest_documents)`。测试直接构造 `MarketDataService(...)` 时默认 `None`，不会写 Chroma。

### 5. `src/app/data/store.py`（改）

新增跨标的研究报查询，供回填使用：

```python
def query_recent_reports(self, limit: int = 500) -> list[ReportRow]:
    sql = (
        f"SELECT {_REPORT_COLUMNS} FROM reports "
        "ORDER BY publish_date DESC LIMIT ?"
    )
    return [_report_from_row(row) for row in self._fetchall(sql, (limit,))]
```

资讯回填复用现有 `query_news(limit=...)`（无 symbol/keyword 时按 `published_at DESC`）。

### 6. `src/app/nodes/research.py`（改）

`_to_evidence` 的 `search_docs` 分支为命中结果加类型标注：

```python
_LABELS = {"news": "资讯", "report": "研报"}
...
label = _LABELS.get(hit.get("kind") or "")
snippet = f"[{label}] {hit['chunk']}" if label else hit["chunk"]
source = f"search_docs:{hit['document_name']}"
if hit.get("url"):
    source = f"{source} {hit['url']}"
```

`Evidence` 模型不改（避免扩散），来源链接拼进 `source`，便于在 state/UI 里追溯。

### 7. 启动回填挂载

- `src/app/api/server.py`：加 `@app.on_event("startup")`（或 lifespan）调用 `from ..services.rag_pipeline import ensure_backfill_started`，启动即触发。
- `src/ui/app.py` `_get_graph()`（L940-944）末尾调用 `ensure_backfill_started()`。
- `src/app/main.py` `main()` 中 `init_db(...)` 后调用一次。

三处都只加 import + 一行调用；`ensure_backfill_started()` 自身去重。

### 8. 配置

`src/app/config.py`：

```python
rag_auto_ingest: bool = True      # 抓取后自动写入 RAG；关闭后仅保留手工导入
rag_backfill_limit: int = 500     # 启动回填时每类（新闻/研报）最多回填条数
```

`.env.example` 在 `CHROMA_DIR` 后补：

```
RAG_AUTO_INGEST=true
RAG_BACKFILL_LIMIT=500
```

### 9. 文档

`README.md` 已知限制第 276 行的「RAG 需要先自行导入文档」改为：RAG 会自动收录数据层抓取到的资讯与研报（元数据+摘要，不含正文），启动时回填最近 `RAG_BACKFILL_LIMIT` 条；手工 `ingest_text` 仍可用于自有文档。RAG 配置段落补充两个新环境变量。

### 10. 测试

- 新增 `tests/test_rag_ingest.py`（全部离线）：
  1. `ChromaIndex(tmp_path, provider="none")` 写入一条资讯文本，`search` 命中且 `kind=="news"`、`symbol/url/published_at` 正确；
  2. 相同文本再次 `ingest_text` 返回 `0`，chunk 数量不增加（判重生效）；
  3. 修改文本后再次写入返回 >0 且检索到新内容；
  4. `ingest_documents("news", [NewsRow...])` 只调用索引且异常行不影响其余行；
  5. `backfill_documents()` 使用临时 `MARKET_DB_PATH`（monkeypatch settings 或直接向 `MarketStore` 写入行）→ 假索引收到新闻与研报；重复执行不报错。
- 修改 `tests/test_research.py` L130 的字段集合断言，加入新可选字段（或改为断言关键字段）。
- 数据层回调测试：构造 `MarketDataService(store=temp, news_providers=[fake], document_ingestor=spy)`，断言抓取成功后 spy 收到 `("news", rows)`；缓存命中时不重复调用。放在 `test_market_service.py` 或新测试文件，用现有 fake provider 模式。

## 五、假设与决策

1. **同步入库**：资讯/研报抓取本身是网络耗时，Embedding 为本地 ONNX 短文档推理，同步写 Chroma 可接受；失败只记日志，绝不影响 `NewsResult/ReportResult` 返回。
2. **判重依赖内容哈希**：同一 id 的摘要可能更新，用文本 sha256 判断是否需要重写；模型/后端切换会切换 Chroma collection，自然触发全量回填。
3. **回填有上限**：默认每类 500 条（仅 `rag_auto_ingest=true`），避免每次启动都长时间占用 CPU；哈希判重保证二次启动近乎零成本。
4. **Chroma metadata 不写 None**，缺失字段直接省略，读取端统一 `.get()`。
5. **不修改 `Evidence` 结构**，来源链接并入 `source` 字符串。
6. **保留手工导入能力**，`ingest_text` 默认 `kind="manual"`，向后兼容。
7. **不改动现有工具注册表**，无新增工具或 API，RAG 对用户完全无感知。

## 六、验收与验证

```bash
# 单元测试（离线，不下载模型、不访问网络）
pytest -q

# 仅新增用例
pytest tests/test_rag_ingest.py -q
```

手工验证：

1. `uvicorn src.app.api.server:app` 启动，日志中应出现回填统计（或至少无异常）；
2. `POST /runs {"user_input": "帮我研究 600519"}`（或 Streamlit「帮我研究 600519」）；
3. 检查 `data/chroma` 中集合文档数增长：

```bash
python - <<'PY'
from src.app.services.rag import get_index
idx = get_index()
print(len(idx._collection.get(include=[] ).get("ids", [])))
PY
```

4. 再次发起同一研究请求，确认不重复写入（`ingest_text` 返回 0）；
5. 问「茅台最近的资讯和研报怎么看」，`search_docs` 证据中出现 `[资讯]/[研报]` 标注及东财链接。

## 七、分批交付（遵循项目规则「单批不超过 5 个文件」）

- **批次 1（RAG 核心）**：`services/rag.py`、`services/rag_pipeline.py`、`models/tool_schemas.py` + `tests/test_rag_ingest.py` 核心判重用例。
- **批次 2（数据层接入）**：`data/service.py`、`data/store.py`、`config.py`、`.env.example` + 回调测试。
- **批次 3（入口与文档）**：`api/server.py`、`ui/app.py`、`main.py`、`nodes/research.py`、`tests/test_research.py`、`README.md`。

每批完成后运行 `pytest -q`，确保全绿再进入下一批。
