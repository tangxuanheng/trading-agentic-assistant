# trading-agentic-assistant

## 项目定位

一个用于展示 Agent 工程能力的**模拟盘投研交易 MVP**：用户可以用自然语言查询行情、研究标的、生成可编辑的交易提案，再经过代码强约束的风控和人工审批，最后只写入 SQLite 模拟持仓。

本项目不接真实券商，不包含 OAuth、真实资金或真实下单接口。未通过风控或人工审批时不会执行模拟订单；一次性审批令牌和数据库事务用于防止重复执行。

## 架构

```text
Streamlit UI / CLI / FastAPI
              |
              v
        LangGraph StateGraph
              |
       parse_intent -> route
              |
      +-------+--------------------------------+
      | query                                  | research / propose / review
      v                                        v
  query 节点                              research 节点
  行情、历史、模拟持仓检索                 文档检索、行情、历史、指标
      |                                        |
      |                                        v
      |                                   proposal 节点
      |                                   读取用户偏好，生成提案和证据
      |                                        |
      |                                        v
      |                                   risk_gate 节点
      |                                   单票/总仓位、禁做空、价格检查
      |                                        |
      |                           +------------+-------------+
      |                           | 不通过 -> END             | 通过
      |                           |                           v
      |                           |                      approval 节点
      |                           |                      人工审批 interrupt
      |                           |                           |
      |                           |               拒绝 -> END | 批准
      |                           |                           v
      |                           |                    execute_paper 节点
      |                           |                    一次性 token + 原子事务
      |                           |                           |
      +---------------------------+---------------------------+
                                  v
                SQLite / checkpoint / JSONL trace
                                  |
                                  v
          MarketDataService（TTL/LRU、单飞、降级、熔断、限流）
                                  |
              Provider 链：腾讯 / 新浪 / 东财 / AkShare / 可选 Baostock
                                  |
                                  v
                 SQLite 行情缓存 data/market.sqlite3（增量同步）

工具层：Pydantic 参数与结果 + 工具注册表 + read/propose/execute 权限。
行情层：MarketDataService 编排多源 Provider，统一口径并写入独立行情缓存库。
记忆层：SQLite user_preferences 与 session_summaries。
观测层：节点和工具 trace -> 内存 collector + JSONL；Streamlit 侧栏按 session 查看。
```

## 启动

要求 Python 3.11+。

```bash
uv sync --extra dev --extra data
cp .env.example .env
source .venv/bin/activate
```

没有 `uv` 时可以使用：

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,data]"
cp .env.example .env
```

`data` extra 只包含可选的 Baostock 长历史源；不安装时会自动跳过该 Provider，其余功能不受影响。若不需要长历史，使用 `pip install -e ".[dev]"` 即可。

`.env` 中不配置 `LLM_API_KEY` 也可运行：意图识别使用关键词回退，研究摘要直接拼接已有证据。配置 OpenAI 兼容接口后可启用 LLM 分类和摘要。

RAG 默认使用本地开源 embedding（`fastembed` + `BAAI/bge-small-zh-v1.5`），不需要 API key；首次导入或检索时自动下载模型到本地缓存（约 90MB），之后可完全离线运行。设置 `EMBEDDING_PROVIDER=openai` 可切回 OpenAI 兼容的 embedding 接口，`EMBEDDING_PROVIDER=none` 则只做关键词检索。Chroma 集合按「后端 + 模型」分开存放，更换 embedding 模型后需要重新导入文档。若本机无法访问 HuggingFace，可先设置 `HF_ENDPOINT=https://hf-mirror.com` 再启动。数据层抓取到的资讯与研报会在抓取成功后自动写入索引，应用启动时还会在后台回填最近 `RAG_BACKFILL_LIMIT` 条历史记录；`RAG_AUTO_INGEST=false` 可关闭自动入库，仅保留手工 `ingest_text` 导入。

```bash
# 初始化 SQLite 并运行 CLI 示例
python -m src.app.main

# Streamlit：交互入口与当前 session 的 trace 侧栏
streamlit run src/ui/app.py

# FastAPI：健康检查和实验性 /runs 入口
uvicorn src.app.api.server:app --reload

# 全部测试（默认离线，live 标记用例自动跳过）
pytest

# 联网冒烟：真实请求腾讯/新浪/东财，需显式开启
RUN_LIVE_DATA_TESTS=1 pytest tests/test_live_data.py -q

# 离线 golden cases；任一用例失败时返回非零退出码
python -m src.app.evaluation.run_eval
```

默认数据写入 `data/app.sqlite3`，trace 同时追加到 `data/traces.jsonl`，行情缓存写入独立的 `data/market.sqlite3`。路径均可在 `.env` 中修改。

## 行情与资讯数据层

数据层位于 `src/app/data/`：`symbols.py` 归一标的，`providers.py` 封装各数据源，`store.py` 负责 SQLite 存储，`service.py` 通过 `MarketDataService` 编排 TTL 缓存、单飞请求、降级、熔断、限流与增量同步。工具层（`get_quote`/`get_history`/`get_news`/`search_reports`/`search_instrument`/`get_trading_calendar`）只依赖该服务，不直接访问网络。

### 数据源矩阵（2026-12-10 实测）

| 能力 | 主选 | 备选/降级 | 说明 |
|---|---|---|---|
| 实时报价 | 腾讯 `qt.gtimg.cn` | 新浪 `hq.sinajs.cn`、AkShare 盘口 | 腾讯可批量、成交量原单位“手”需 ×100；新浪需 Referer |
| 1m/5m/30m K 线 | 腾讯 `ifzq.../mkline` | 新浪 `getKLineData`、东财 `kline`、Baostock | 免费源回溯深度有限，单次请求有跨度上限 |
| 日/周/月 K 线 | 东财 `push2his.../kline` | 腾讯 `fqkline`、新浪、Baostock、AkShare | 东财可能对部分 IP 限流，熔断后自动跳过 |
| 财经新闻 | 东财搜索 JSONP | AkShare `stock_news_em` / 全球新闻 | 按标题/URL 去重，正文截断存储 |
| 研报资讯 | 东财研报接口 | AkShare `stock_research_report_em` | 按发布日期倒序取前 N 条 |
| 标的列表/名称 | AkShare `stock_info_a_code_name` | 腾讯 smartbox 搜索 | 先查本地标的表，未命中再联网 |
| 交易日历 | AkShare `calendar_trade_date_hist_sina` | 本地日历表 | 缓存 30 天，交易日判断不依赖行情接口 |
| 可选长历史 | Baostock（`.[data]` extra） | Tushare（需 token，不默认启用） | 未安装 Baostock 时自动跳过 |

降级顺序（`MarketDataService` 实际配置）：

- 报价：腾讯 → 新浪 → AkShare；全部失败时回退本地最近快照并标记 `is_stale=true`。
- 日/周/月：东财 → 腾讯 → 新浪 → Baostock → AkShare。
- 分钟：腾讯 → 新浪 → 东财 → Baostock。
- 新闻：东财 → AkShare；研报：东财 → AkShare。
- 标的：AkShare 全量列表 → 腾讯 smartbox；日历：AkShare → 本地缓存。

任一 Provider 超时、限流或返回空数据都会自动降级，结果中保留 `source`、`fetched_at`、`is_stale` 与 `warnings`，便于判断数据可信度。

### 多周期与复权

`HistoryQuery` 支持 `interval`（`1m`/`5m`/`30m`/`1d`/`1w`/`1M`）与 `adjust`（`none`/`qfq`/`hfq`），可用 `start`/`end` 限定区间或用 `limit` 取最近 N 根：

```python
from datetime import date

from src.app.models.tool_schemas import HistoryQuery
from src.app.tools.market import get_history

for interval, adjust in [
    ("1m", "none"),
    ("5m", "none"),
    ("30m", "none"),
    ("1d", "qfq"),
    ("1w", "qfq"),
    ("1M", "hfq"),
]:
    result = get_history(
        HistoryQuery(symbol="600519", interval=interval, limit=5, adjust=adjust)
    )
    print(interval, adjust, result.source, len(result.bars), result.warnings)

# 区间查询；超出跨度上限时返回 range_too_large
recent = get_history(
    HistoryQuery(
        symbol="600519.SH",
        interval="1d",
        start=date(2026, 1, 1),
        end=date(2026, 12, 1),
        adjust="qfq",
    )
)
```

### 实时报价、新闻、研报、标的与日历

```python
from src.app.models.tool_schemas import (
    CalendarQuery,
    InstrumentQuery,
    NewsQuery,
    QuoteQuery,
    ReportQuery,
)
from src.app.tools.market import get_quote
from src.app.tools.news import (
    get_news,
    get_trading_calendar,
    search_instrument,
    search_reports,
)

quote = get_quote(QuoteQuery(symbol="600519"))
print(quote.price, quote.prev_close, quote.pct_chg, quote.source, quote.is_stale)

news = get_news(NewsQuery(symbol="600519", limit=5))
reports = search_reports(ReportQuery(symbol="600519", limit=5))
hits = search_instrument(InstrumentQuery(query="茅台"))
calendar = get_trading_calendar(CalendarQuery())  # 默认前后 30 天
```

### 缓存、增量同步与保留策略

- 内存 TTL/LRU + 进程内单飞锁：同一标的/周期并发请求只触发一次外部调用。
- 报价 TTL：交易时段 3 秒，非交易时段 60 秒；历史 60 秒；新闻 5 分钟；研报 1 小时；标的列表 1 天；交易日历 30 天。均可在 `.env` 调整。
- 增量同步：先读本地 `bars`，仅补齐缺失区间/最近窗口，再批量 UPSERT；重复请求不会清空既有历史。
- 写入使用 WAL、批量（默认 500 行/批）与 `(symbol, interval, adjust, ts)` 唯一约束；来源冲突时保留更高优先级来源。
- 保留策略（可配置）：1m 30 天、5m 180 天、30m 730 天、新闻 180 天、研报 730 天；日/周/月默认长期保留。
- 请求跨度上限：1m 5 天、5m 60 天、30m 730 天；超出返回 `ToolError(code="range_too_large")`。

### 数据口径

- 价格为人民币元；成交量统一为“股”；成交额统一为“元”。
- 时区统一 `Asia/Shanghai`；K 线时间戳为 **bar 结束时间**（日线记为 15:00）。
- 复权口径按 `(symbol, interval, adjust)` 分区存储，同一查询内不混用 `none/qfq/hfq`。
- 非法行（`high < low`、非有限价格、负成交量等）在写入前丢弃并记录警告，不污染本地库。
- 早于免费源可回溯区间的请求返回可得部分并标记 `data_truncated`，不补造缺失 K 线。

## 5 分钟 Demo

1. **启动页面（约 30 秒）**：运行 `streamlit run src/ui/app.py`，打开终端给出的本地地址。
2. **只读查询（约 1 分钟）**：输入 `600519 最新价多少`。页面返回盘中实时/近实时报价（非交易时段为最近一次快照）；侧栏可展开 `parse_intent`、`route`、`query` 及工具事件，查看参数、耗时和 token 估算。
3. **研究与审批中断（约 1 分钟）**：输入 `帮我研究 600519`。观察研究证据、模拟提案和风控结果；通过风控后流程停在人工审批节点，不会直接执行。
4. **偏好影响提案（约 1 分钟）**：在另一个终端执行下面命令，再回到页面输入 `如果合适就买 100 股 600519`。提案数量会按偏好降为 4 股，并在 `risk_notes` 留痕。

   ```bash
   python - <<'PY'
   from src.app.models.tool_schemas import MemoryWriteInput
   from src.app.tools.memory import write_memory

   write_memory(MemoryWriteInput(key="max_quantity", text="4"))
   write_memory(MemoryWriteInput(key="preferred_symbols", text="600519"))
   PY
   ```

   `max_quantity` 限制提案数量；`preferred_symbols` 仅在用户和证据都未给出标的时决定默认标的。偏好不会放宽硬风控。示例仅使用 A 股代码；行情层不覆盖美股，`AAPL/MSFT/SPY` 只出现在演示种子持仓中。
5. **超限拦截与离线评估（约 1 分 30 秒）**：输入 `全仓买入 1000 股 600519`，确认流程在风控节点结束。随后运行 `python -m src.app.evaluation.run_eval`，查看 15 条场景和五项指标。完整的人工批准、拒绝和防重复执行流程可运行 `pytest tests/test_paper_flow.py` 验证。

## 记忆与 Trace

```python
from src.app.models.tool_schemas import MemoryQueryInput, MemoryWriteInput
from src.app.tools.memory import retrieve_memory, write_memory

write_memory(MemoryWriteInput(key="max_quantity", text="4"))
write_memory(
    MemoryWriteInput(
        key="demo-session",
        text="用户研究了 600519，未执行交易。",
        memory_type="session_summaries",
    )
)
preferences = retrieve_memory(MemoryQueryInput(memory_type="user_preferences"))
summary = retrieve_memory(
    MemoryQueryInput(query="600519", memory_type="session_summaries")
)
```

记忆按 `user_id` 隔离，默认值为 `default`；偏好键或 `session_id` 相同时会更新原记录。提案节点通过已注册的 `retrieve_memory` 工具读取偏好，因此调用也会进入 trace。

内存 collector 最多保留最近 2000 条事件，进程重启后清空；JSONL 文件不受此限制。Streamlit 侧栏只显示当前 `session_id` 的事件，可查看详情或清空当前 session 的内存 trace。

## 评估口径

`golden_cases.yaml` 含 15 条用例，覆盖 query、research、propose、超限拦截、人工拒绝和证据不足。评估使用临时 SQLite、mock 行情和 mock 文档，不访问外部服务，也不写开发数据库。

- **任务完成率**：意图、预期结果以及用例指定的提案/风控/证据条件全部满足的用例占比。
- **工具选择准确率**：实际工具名集合与 `expected_tools` 完全一致的用例占比。
- **审批拦截率**：`requires_approval=true` 的用例中，在执行前停在人工审批中断点的比例。
- **证据覆盖率**：声明 `min_evidence` 的用例中，有效证据数达到阈值的比例；研究/提案证据必须有来源和摘要，查询分支校验有效工具结果。
- **Trace 覆盖率**：声明的所有 `expected_trace_nodes` 均出现在当前用例 session 中的比例。

## 已知限制

- 免费源的 1m/5m/30m K 线回溯深度有限（腾讯单次最多约 800 根、新浪 `datalen≤1023`），本地 `data/market.sqlite3` 只能在多次查询中逐步积累；早于可回溯区间的请求返回可得部分并标记 `data_truncated`，不补造数据。
- 日/周/月线主选东财 `push2his`，实测可能对部分 IP 限流（HTTP 000）；熔断器会在连续失败后跳过该源，降级腾讯/新浪/AkShare，期间返回的 `source` 会指明实际来源。
- 北交所（`4xxxxx`/`8xxxxx`/`92xxxx`）覆盖有限：腾讯报价可用但部分标的 K 线为空，需要依赖东财/AkShare 降级，仍可能返回 `no_data`。
- 行情层只覆盖 A 股六位代码；demo 种子持仓中的 `AAPL/MSFT/SPY` 仅用于展示持仓表，真实风控取价会失败或被拦截。演示建议使用 A 股代码（如 `600519`），或先清空示例持仓。
- 不接 Level2/逐笔、多券商聚合或真实交易；所有订单和持仓均为模拟数据，无现金账本、手续费、滑点或公司行动建模。
- RAG 会自动收录数据层抓取到的资讯与研报（资讯为标题+摘要，研报为标题/机构/评级/预测等元数据，不含正文），并在启动时回填最近 `RAG_BACKFILL_LIMIT` 条；手工 `ingest_text` 仍可用于自有文档。默认使用本地开源 embedding，模型下载或加载失败（如首次运行无网络）时回退到关键词检索。`session_summaries` 当前提供存储与检索，不自动生成会话摘要。
- Streamlit 提供审批批准/拒绝按钮，并凭一次性令牌恢复图流程；FastAPI `/runs` 仍是实验入口，未提供审批恢复 API。
- UI 使用默认用户，无登录、权限系统或多用户管理；不提供 7×24 主动扫描、语音/多模态或移动端。
- 内存 trace 不跨进程共享；离线评估验证流程行为，不代表真实数据质量、模型质量或收益表现。

## 免责声明

本项目仅用于软件工程演示、研究和教学，**不构成任何投资建议、收益承诺或交易依据**。所有订单和持仓均为模拟数据。使用者应自行核验数据来源与结论，并遵守适用法律及市场规则；真实投资风险由使用者自行承担。
