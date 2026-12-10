# Tasks

- [x] Task 1: 建立数据模型、标的规范化与配置骨架
  - [x] SubTask 1.1: 扩展 `tool_schemas.py`：`Interval/Adjust`、`HistoryQuery`（interval/start/end/limit/adjust）、`Bar`（date/ts/amount）、`Quote` 实时字段、新闻/研报/标的/日历模型、`ToolError.provider`
  - [x] SubTask 1.2: 新增 `src/app/data/symbols.py`：代码/前缀/`code.exchange`/中文名归一；沪/深/北交所推断；指数显式后缀；歧义处理
  - [x] SubTask 1.3: 在 `config.py` 与 `.env.example` 增加行情库路径、TTL、超时、限流、熔断、保留天数等配置
  - [x] SubTask 1.4: 新增 `tests/test_symbols.py` 与 schema 校验测试
  - 验收：`pytest tests/test_symbols.py` 通过；现有模块可正常导入

- [x] Task 2: 实现 SQLite 行情存储与保留策略
  - [x] SubTask 2.1: 新增 `src/app/persistence/market_tables.sql`：`instruments/trade_calendar/bars/latest_quotes/news/reports/sync_state`
  - [x] SubTask 2.2: 新增 `src/app/data/store.py`：初始化、WAL/超时/缓存 PRAGMA、批量 UPSERT、按区间/最近 N 条查询、最新 bar、同步水位、清理过期数据
  - [x] SubTask 2.3: 写入幂等与来源优先级合并规则；bars 表 `(symbol,interval,adjust,ts)` 唯一
  - [x] SubTask 2.4: 新增 `tests/test_market_store.py`：临时库建表、重复 UPSERT、区间查询、增量水位、保留清理
  - 验收：`pytest tests/test_market_store.py` 通过；重复写入不产生重复行

- [x] Task 3: 实现行情 Provider（报价 + 多周期 K 线）
  - [x] SubTask 3.1: 新增 `src/app/data/providers.py`：HTTP 客户端（超时/重试/UA）、令牌桶限流、熔断器、统一 `ProviderError`
  - [x] SubTask 3.2: 腾讯 Provider：批量报价、`fqkline`（日/周/月、qfq/hfq）、`mkline`（1m/5m/30m）；字段顺序、成交量手→股、时间归一
  - [x] SubTask 3.3: 新浪 Provider：批量报价（Referer）、`getKLineData`（1m/5m/30m/日线）；成交量股、金额元
  - [x] SubTask 3.4: 东财 Provider：`kline`（klt=1/5/30/101/102/103，fqt=0/1/2）；AkShare 适配层（新旧函数名回退）；Baostock 可选适配（未安装自动跳过）
  - [x] SubTask 3.5: 录制/构造 fixture（腾讯报价、腾讯日线/分钟线、新浪报价/分钟线、东财 K 线），新增 `tests/test_providers_market.py`
  - 验收：`pytest tests/test_providers_market.py` 通过；不联网；六种周期解析正确

- [x] Task 4: 实现资讯、研报、标的与日历 Provider
  - [x] SubTask 4.1: 东财新闻搜索（JSONP 解析、正文截断）与 AkShare 新闻回退；新闻去重键
  - [x] SubTask 4.2: 东财研报接口（机构/评级/盈利预测/链接）与 AkShare 研报回退
  - [x] SubTask 4.3: 标的列表/名称搜索：AkShare 列表 + 腾讯 smartbox；本地优先
  - [x] SubTask 4.4: 交易日历：AkShare `calendar_trade_date_hist_sina`，本地缓存
  - [x] SubTask 4.5: 新增 `tests/test_providers_info.py`（fixture + fake）
  - 验收：`pytest tests/test_providers_info.py` 通过；新闻/研报/日历解析字段完整

- [x] Task 5: 实现 MarketDataService 编排
  - [x] SubTask 5.1: TTL/LRU 内存缓存（报价/标的/日历/历史窗口）+ 单飞锁，避免并发重复拉取
  - [x] SubTask 5.2: 能力级降级链：报价 `腾讯→新浪→AkShare`（东财报价接口不稳定，不纳入）；日/周/月 `东财→腾讯→新浪→Baostock`；分钟 `腾讯→新浪→东财→Baostock`；新闻 `东财→AkShare`；研报 `东财→AkShare`
  - [x] SubTask 5.3: 增量同步与缺口判断：读本地→补最新窗口/缺失区间→UPSERT→更新 `sync_state`；失败时本地 stale 回退
  - [x] SubTask 5.4: 数据校验（OHLC 关系、有限值、非负量、去重）、单位/时区/复权归一、`data_truncated` 与来源冲突处理
  - [x] SubTask 5.5: 交易时段判定与报价 TTL；保留清理触发
  - [x] SubTask 5.6: 新增 `tests/test_market_service.py`：缓存命中零外部调用、降级、全失败、stale 回退、非法数据丢弃、并发单飞
  - 验收：`pytest tests/test_market_service.py` 通过；可用 fake Provider 完全离线运行

- [x] Task 6: 工具注册与节点接入
  - [x] SubTask 6.1: 重写 `tools/market.py`：`get_quote`（实时）、`get_history`（六周期/复权/区间）、`compute_indicator`（interval），统一错误转换
  - [x] SubTask 6.2: 新增 `tools/news.py`：`get_news`、`search_reports`、`search_instrument`、`get_trading_calendar`；注册到 `tools/__init__.py`
  - [x] SubTask 6.3: `query` 节点识别周期关键词；`research` 节点按“新闻/资讯/消息”“研报/评级/目标价”按需调用新工具；`proposal` 证据支持新闻/研报；`llm.py` 关键词补充“新闻/资讯/消息”
  - [x] SubTask 6.4: 更新 `run_eval.py` 与 `golden_cases.yaml`（`research-nvda` 增加 `get_news`），注入 fake Provider，保持 15 条用例与五项指标
  - [x] SubTask 6.5: 更新 `tests/test_tools.py`、`test_smoke.py`、`test_paper_flow.py` 的 market mock 为 fake Service/Provider；补充工具注册、schema、错误路径测试
  - [x] SubTask 6.6: 检查 Streamlit `_collect_market` 与新字段兼容（`price/as_of/bars[-1].close`），必要时最小展示调整
  - 验收：`pytest tests/test_tools.py tests/test_smoke.py tests/test_paper_flow.py tests/test_evaluation.py` 通过

- [x] Task 7: 配置、依赖、文档与全量验证
  - [x] SubTask 7.1: `pyproject.toml` 增加 `httpx` 运行时依赖与可选 `baostock` extra；确认 akshare 版本兼容处理
  - [x] SubTask 7.2: README 增加数据源矩阵、六周期/复权用法、缓存与保留策略、1m 回溯/北交所/东财限流限制、联网冒烟命令
  - [x] SubTask 7.3: 增加 `RUN_LIVE_DATA_TESTS=1` 的 live 冒烟测试（默认 skip）
  - [x] SubTask 7.4: 执行全量 `pytest` 与 `python -m src.app.evaluation.run_eval`，修复回归
  - 验收：全量测试通过；离线评估 15/15；README/.env 与实际配置一致

- [x] Task 8: 补强节点路由测试与文案一致性（验证阶段）
  - [x] SubTask 8.1: 修正 `proposal.py` 证据文案：`get_quote` 用“最新价”，`get_history` 使用 `data.get("interval","1d")`，不再写死“日收盘/日线”
  - [x] SubTask 8.2: 新增 `tests/test_market_nodes.py`：覆盖 `_detect_interval` 六种周期、query 节点按 interval 传参、query 新闻/研报路由、research 新闻/研报按需调用
  - [x] SubTask 8.3: 运行节点相关测试与离线评估，确认无回归
  - 验收：新增测试通过；`run_eval` 15/15

# Task Dependencies

- Task 2 依赖 Task 1
- Task 3 依赖 Task 1
- Task 4 依赖 Task 1
- Task 5 依赖 Task 2、Task 3、Task 4
- Task 6 依赖 Task 5
- Task 7 依赖 Task 6
- Task 2、Task 3、Task 4 可在 Task 1 完成后并行
