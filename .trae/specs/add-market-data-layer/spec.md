# A 股行情数据获取与本地存储 Spec

## Why

当前行情层（[market.py](file:///home/tang/trading-agentic-assistant/src/app/tools/market.py)）只通过 AkShare 的东财日线接口取数：没有盘中实时价、没有 1m/5m/30m/周线/月线、没有新闻与研报、没有持久化缓存；且实测东财 push2 会对本机 IP 限流，AkShare 1.20.76 又重命名了多个接口。需要一套**多源可降级、统一口径、本地增量缓存**的数据层，保证查询/研究/提案节点拿到的数据可靠、一致、可追溯，同时控制外部请求量和磁盘占用。

## What Changes

- 新增 `src/app/data/` 数据层：标的规范化、Provider 抽象、SQLite 存储、编排服务（TTL/LRU、单飞、降级、熔断、限流、增量同步）。
- 新增独立行情缓存库 `data/market.sqlite3`（与业务库 `app.sqlite3` 分离）；WAL、覆盖索引、批量 UPSERT、按周期保留策略。
- 扩展 Pydantic 模型与工具：`get_quote` 改为盘中实时价；`get_history` 支持 `1m/5m/30m/1d/1w/1M` 与复权；新增 `search_instrument`、`get_news`、`search_reports`、`get_trading_calendar`。
- `query` / `research` / `proposal` 节点接入多周期数据；研究分支按关键词按需拉取新闻/研报。
- **BREAKING**：`HistoryQuery.days` 由 `interval + start/end/limit + adjust` 取代；内部调用方、golden cases mock、测试同步更新。
- 更新 `pyproject.toml`、`.env.example`、README 的依赖、配置、数据源与已知限制说明。
- 不新增任何真实交易、Level2/逐笔、多券商接口。

## Impact

- Affected specs：`market-data`（新增）、`tool-schema`、`agent-graph`、`evaluation`、`ui`
- Affected code：
  - 新增：`src/app/data/{__init__,symbols,providers,store,service}.py`、`src/app/persistence/market_tables.sql`、`src/app/tools/news.py`
  - 修改：`src/app/models/tool_schemas.py`、`src/app/tools/market.py`、`src/app/tools/__init__.py`、`src/app/nodes/{query,research,proposal}.py`、`src/app/services/llm.py`、`src/app/config.py`、`src/app/evaluation/run_eval.py`、`src/app/evaluation/golden_cases.yaml`
  - 测试：新增 `tests/test_symbols.py`、`tests/test_market_store.py`、`tests/test_providers_market.py`、`tests/test_providers_info.py`、`tests/test_market_service.py`；更新 `tests/test_tools.py`、`tests/test_smoke.py`、`tests/test_paper_flow.py`
  - 文档/依赖：`README.md`、`.env.example`、`pyproject.toml`

## 数据源调研结论（2026-12-10 实测）

| 能力 | 主选 | 备选 | 接口/函数 | 实测结果 | 限制与处理 |
|---|---|---|---|---|---|
| 实时行情 | 腾讯 | 新浪、东财、AkShare | `qt.gtimg.cn/q=`；`hq.sinajs.cn/list=` | 腾讯 200，GBK，可批量；新浪 200（需 Referer） | 腾讯成交量单位=手，需 ×100；新浪已是股 |
| 1m/5m/30m K 线 | 腾讯 | 新浪、东财、Baostock（可选） | 腾讯 `ifzq.gtimg.cn/.../mkline`；新浪 `getKLineData?scale=` | 腾讯 m1/m5/m15/m30/m60 均可用，单次最多 800 根；新浪 scale=1/5/30 可用，datalen≤1023 | 免费源回溯深度有限；本地库按需积累，超出覆盖返回 `data_truncated`，不伪造 |
| 日/周/月 K 线 | 东财 | 腾讯、新浪、Baostock（可选） | 东财 `push2his.../kline/get`（klt=101/102/103）；腾讯 `fqkline` | 腾讯日线单次最多 641 根，周/月同理；东财当前 IP 被限流（HTTP 000） | 东财做全量主选，失败由熔断跳过；腾讯/新浪做近期备选 |
| 财经新闻 | 东财搜索 | AkShare | `search-api-web.eastmoney.com/search/jsonp`；`stock_news_em`；`stock_news_global_cls` | 东财搜索 200；AkShare 新闻 200 | 新闻正文截断存储；按标题/URL 去重；TTL 5 分钟 |
| 研报资讯 | 东财研报 | AkShare | `reportapi.eastmoney.com/report/list`；`stock_research_report_em` | 东财 200（单票 783 条）；AkShare 200 | 单票按时间倒序取前 N；TTL 1 小时 |
| 股票列表/名称 | AkShare | 腾讯 smartbox | `stock_info_a_code_name`；`smartbox.gtimg.cn/s3/` | AkShare 5583 条；smartbox 200 | 列表每日缓存；名称搜索先查本地再联网 |
| 交易日历 | AkShare | 本地表 | `calendar_trade_date_hist_sina` | 200，8797 条 | 缓存 30 天；交易日判断不依赖行情接口 |
| 可选长历史 | Baostock | Tushare（需 token） | `query_history_k_data_plus` | 未安装，接口成熟 | 作为可选 extras，未安装自动跳过；Tushare 不作为默认 |

关键实测细节：
- 腾讯 K 线数组顺序为 `[时间, 开, 收, 高, 低, 量(手)]`，新浪为 `[时间, 开, 高, 低, 收, 量(股), 额]`，东财字段串为 `日期,开,收,高,低,量,额,...`；解析层必须显式映射，不能按列名猜。
- 腾讯报价字段：3=现价、4=昨收、5=今开、6=量(手)、30=时间、33=高、34=低、37=额(万元)、38=换手、47/48=涨跌停价。
- 新浪报价字段：1=开、2=昨收、3=现价、4=高、5=低、8=量(股)、9=额(元)、30=日期、31=时间。
- 北交所：腾讯 `bj` 报价可用，但部分标的 K 线返回空；降级东财/AkShare，README 标注覆盖有限。
- AkShare 1.20.76 出现 `stock_zh_a_hist → stock_zh_a_hist_em`、`tool_trade_date_hist_sina → calendar_trade_date_hist_sina` 等重命名；AkShare 适配层必须用 `getattr`/新旧名回退，不能硬编码单一函数名。

## ADDED Requirements

### Requirement: 多源行情 Provider 与降级

系统 SHALL 为报价、K 线、新闻、研报、标的、日历分别提供独立 Provider 接口，并按能力配置优先级链；任一 Provider 超时、限流或返回空数据时，自动降级到下一个 Provider，并在结果中记录实际来源。

#### Scenario: 主源失败自动降级
- **WHEN** 腾讯报价请求超时或返回非 200
- **THEN** 系统在超时时间内切换新浪/东财，返回带 `source="sina"` 的报价，并标记 `fallback_used=true`

#### Scenario: 全部 Provider 失败
- **WHEN** 所有报价源均失败且本地无可用数据
- **THEN** 工具返回结构化 `ToolError(code="network_error"|"timeout"|"rate_limited")`，不抛出未捕获异常

#### Scenario: 熔断避免持续打爆限流源
- **WHEN** 某 Provider 连续失败达到阈值
- **THEN** 该 Provider 进入冷却期，后续请求直接跳过；冷却结束后再尝试

### Requirement: 本地 SQLite 存储与增量同步

系统 SHALL 使用独立 SQLite 库持久化 K 线、最新报价、新闻、研报、标的、交易日历与同步水位；写入必须幂等，重复请求不得重复全量拉取。

#### Scenario: 重复查询命中本地缓存
- **WHEN** 用户在 TTL 内重复查询同一标的同一周期
- **THEN** 直接返回本地/内存缓存，外部 Provider 调用次数为 0

#### Scenario: 增量补齐
- **WHEN** 本地已有某标的日线到 T-1，用户再次查询
- **THEN** 只请求缺失区间/最近窗口，UPSERT 后返回完整区间，不删除既有历史

#### Scenario: 本地有数据但外部失败
- **WHEN** Provider 全部失败但本地存在覆盖请求区间的数据
- **THEN** 返回本地数据并标记 `is_stale=true` 与 `warnings=["provider_unavailable_using_cache"]`

### Requirement: 多周期历史 K 线

系统 SHALL 支持 `1m`、`5m`、`30m`、`1d`、`1w`、`1M` 六种周期，支持 `none/qfq/hfq` 复权口径，并对请求跨度设置上限以控制内存与磁盘。

#### Scenario: 六种周期查询
- **WHEN** 用户请求 `600519.SH` 的 `1m/5m/30m/1d/1w/1M`
- **THEN** 返回按时间升序、字段完整的 OHLCV 结果，且 `interval` 与请求一致

#### Scenario: 复权口径隔离
- **WHEN** 用户分别请求 `adjust=none` 与 `adjust=qfq`
- **THEN** 两组数据在不同 `adjust` 分区存储，互不覆盖；同一查询内不得混用

#### Scenario: 超出源码回溯上限
- **WHEN** 请求的 1m 区间早于免费源可回溯范围
- **THEN** 返回可得部分并附带 `warnings=["data_truncated"]`，不编造缺失 K 线

#### Scenario: 区间过大
- **WHEN** 单次请求跨度超过配置上限（如 1m > 5 个交易日）
- **THEN** 返回 `ToolError(code="range_too_large")`，提示缩小范围或改用更大周期

### Requirement: 盘中实时行情

系统 SHALL 提供盘中实时/近实时报价，包含现价、昨收、开高低、成交量、成交额、涨跌幅、时间戳与来源；交易时段与非交易时段使用不同 TTL。

#### Scenario: 交易时段短 TTL
- **WHEN** 交易日 09:15–11:30 或 13:00–15:00 内重复查询
- **THEN** TTL 默认 3 秒，超时后刷新；非交易时段 TTL 默认 60 秒

#### Scenario: 非交易日查询
- **WHEN** 周末或节假日查询
- **THEN** 返回最近一次收盘快照，`is_stale=true`，并保留原始行情时间

### Requirement: 股票信息查询

系统 SHALL 支持按代码、`code.exchange`、`sh/sz/bj` 前缀、中文名称搜索标的，并返回规范代码、名称、交易所、板块与状态。

#### Scenario: 多种输入形式归一
- **WHEN** 输入 `600519`、`sh600519`、`600519.SH`、`SH600519`
- **THEN** 均解析为 `600519.SH`，并返回同一标的

#### Scenario: 名称搜索
- **WHEN** 用户搜索“茅台”
- **THEN** 优先命中本地标的表，未命中时联网搜索并缓存结果

### Requirement: 财经新闻与研报资讯

系统 SHALL 支持按标的/关键词查询新闻、按标的查询研报，结果包含标题、来源、发布时间、链接/摘要，并落库去重。

#### Scenario: 新闻查询与去重
- **WHEN** 同一标的在 TTL 内重复查询新闻
- **THEN** 返回本地去重结果，同一标题/URL 只出现一次，外部请求不重复

#### Scenario: 研报查询
- **WHEN** 用户查询 `600519` 研报
- **THEN** 返回按发布日期倒序的研报列表，含机构、评级、盈利预测与链接；外部失败时返回本地缓存或结构化错误

### Requirement: 交易日历与数据新鲜度

系统 SHALL 提供交易日历（某日是否开市、前后交易日），并基于日历与行情时间戳判断数据是否新鲜。

#### Scenario: 判断是否开市
- **WHEN** 查询某日期区间
- **THEN** 返回每日 `is_open`，周末/节假日为 false；日历不可用时使用本地缓存并标记 stale

#### Scenario: 新鲜度标记
- **WHEN** 返回报价或 K 线
- **THEN** 结果包含 `source`、`fetched_at`、`is_stale`，调用方可据此决定是否提示用户

### Requirement: 数据口径一致性与质量校验

系统 SHALL 统一标的、时间、价格、成交量、成交额、复权口径，并在写入前校验数据质量。

#### Scenario: 单位与时间归一
- **WHEN** 不同 Provider 返回同一根 K 线
- **THEN** 成交量统一为“股”、成交额统一为“元”、价格为“元”、时间为 `Asia/Shanghai`，K 线时间戳统一为 bar 结束时间

#### Scenario: 非法行情被拒绝
- **WHEN** Provider 返回 `high < low`、价格非有限值、成交量为负或时间重复冲突
- **THEN** 丢弃非法行并记录警告；若全部非法则返回 `data_error`，不污染本地库

#### Scenario: 来源冲突
- **WHEN** 同一 `(symbol, interval, adjust, ts)` 已有数据又被低优先级 Provider 返回
- **THEN** 默认保留高优先级数据；仅当新数据 `fetched_at` 更新且来源优先级不低于原来源时更新

### Requirement: 资源占用与性能

系统 SHALL 通过内存 TTL/LRU、单飞请求、批量写入、WAL、按周期保留策略控制资源占用，并满足可测量的性能目标。

#### Scenario: 本地命中性能
- **WHEN** 查询命中内存或 SQLite 缓存
- **THEN** P95 响应时间 < 50ms，且不发起外部请求

#### Scenario: 冷请求性能
- **WHEN** 首次请求腾讯/新浪行情
- **THEN** 在默认 3s 连接 + 5s 读超时内完成或降级，不无限等待

#### Scenario: 数据保留
- **WHEN** 启动或每日首次访问触发清理
- **THEN** 按配置删除过期 1m/5m/30m 数据、新闻与研报；日/周/月默认长期保留

### Requirement: 可测试与离线验证

系统 SHALL 默认不访问外部网络即可运行全部测试；联网冒烟测试必须显式开启。

#### Scenario: 离线单元测试
- **WHEN** 执行 `pytest`
- **THEN** Provider 解析、存储、降级、缓存、校验均使用 fixture/fake，不产生真实网络请求

#### Scenario: 联网冒烟
- **WHEN** 设置 `RUN_LIVE_DATA_TESTS=1` 并执行标记为 `live` 的测试
- **THEN** 验证腾讯/新浪/东财至少各一条真实报价或 K 线链路

## MODIFIED Requirements

### Requirement: get_quote

由“AkShare 日线收盘价”改为“盘中实时/近实时报价”。保留 `symbol/price/currency/as_of/error` 字段以兼容现有 UI；新增 `prev_close/open/high/low/volume/amount/pct_chg/source/is_stale`。

#### Scenario: 查询最新价
- **WHEN** 用户查询 `600519`
- **THEN** 返回腾讯/新浪/东财降级链得到的现价与行情时间，而非仅昨日收盘

### Requirement: get_history

由“仅日线 + days”改为“六周期 + 区间/条数 + 复权 + 本地增量缓存”。返回 `interval/adjust/source/fetched_at/cache_hit/is_stale/warnings`。

#### Scenario: 查询 30 分钟线
- **WHEN** 用户请求 `interval="30m", limit=100`
- **THEN** 优先读本地 SQLite，缺失时从腾讯/新浪补齐并返回最近 100 根

### Requirement: compute_indicator

由“固定日线”改为“按请求周期计算”；`IndicatorQuery` 新增 `interval`（默认 `1d`），历史窗口按周期自动放大。

### Requirement: query/research/proposal 节点

- `query`：识别“1分钟/5分钟/30分钟/周线/月线”等关键词，调用对应周期；默认日线。
- `research`：保留既有证据链；当输入含“新闻/资讯/消息”时追加 `get_news`，含“研报/评级/目标价”时追加 `search_reports`；新闻/研报可作为证据来源。
- `proposal`：证据构建支持新闻/研报摘要，现有风控与审批逻辑不变。

### Requirement: 评估与 mock

`run_eval.py` 的离线评估改为注入 fake Provider/Service，覆盖行情、新闻、研报、日历；golden case `research-nvda` 的 `expected_tools` 增加 `get_news`，其余 15 条用例与五类指标保持不变。

## REMOVED Requirements

### Requirement: 单一行情源 AkShare 日线

**Reason**：东财 push2 实测限流、AkShare 接口重命名、无实时/多周期/新闻/研报能力。

**Migration**：AkShare 降级为可选 Provider；默认走腾讯/新浪/东财多源链；本地 SQLite 缓存与增量同步承接历史数据。

## 补充数据建议（用户未提及但建议知晓）

### 本次纳入（P0，支撑正确性与一致性）
1. **交易日历**：判断是否开市、数据是否新鲜、增量边界；避免周末/节假日误判“数据缺失”。
2. **标的元数据与交易状态**：代码、名称、交易所、板块、ST/停牌/涨跌停价；防止对停牌或退市标的生成错误提案。
3. **复权口径与除权除息**：`none/qfq/hfq` 分区存储；避免跨除权日价格跳变导致指标/收益计算错误。
4. **数据来源与新鲜度元数据**：`source/fetched_at/is_stale`；让 Agent 与用户知道数据可信度。
5. **指数行情**：上证/深证/创业板/沪深300 作为市场基准；可直接用 `get_quote("000001.SH")` 获取。

### 建议后续（P1，投研增强）
6. 估值指标：PE/PB/PS/股息率/总市值/流通市值。
7. 财务摘要、业绩预告/快报、三大报表关键项。
8. 资金流向（主力/北向）、龙虎榜、融资融券。
9. 行业/概念/板块分类与成分股。
10. 公司公告（巨潮/交易所）、分红送转、停复牌。
11. ETF/基金/可转债行情（若扩展标的范围）。

### 暂不纳入（P2，受规则或免费源限制）
12. 实时 Level2/逐笔成交：项目规则明确禁止，免费源也不可靠。
13. 期货/期权/外盘/宏观：超出当前 A 股模拟盘 MVP 范围。

## 非目标

- 不接真实券商、真实资金、OAuth 或任何下单接口。
- 不做 Level2/逐笔、多券商聚合、7×24 全市场主动扫描。
- 不引入 Redis/消息队列；缓存仅内存 + SQLite。
- 不重写 Streamlit 页面；仅保证现有行情/证据卡片兼容，必要时补充新闻/研报证据展示。

## 验收指标

- `pytest` 全绿；`python -m src.app.evaluation.run_eval` 15/15 通过，五项指标保持 1.0。
- 六种周期、三种复权、多源降级、缓存命中、增量同步、熔断/限流、数据校验均有单元测试。
- 本地命中 P95 < 50ms；冷请求不超过配置超时；重复查询外部调用为 0。
- 默认测试不联网；`RUN_LIVE_DATA_TESTS=1` 时可跑通腾讯/新浪/东财冒烟。
- README 明确数据源、口径、限制（尤其 1m 回溯深度、北交所覆盖、东财限流）与免责声明。
