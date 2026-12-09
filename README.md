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

工具层：Pydantic 参数与结果 + 工具注册表 + read/propose/execute 权限。
记忆层：SQLite user_preferences 与 session_summaries。
观测层：节点和工具 trace -> 内存 collector + JSONL；Streamlit 侧栏按 session 查看。
```

## 启动

要求 Python 3.11+。

```bash
uv sync --extra dev
cp .env.example .env
source .venv/bin/activate
```

没有 `uv` 时可以使用：

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

`.env` 中不配置 `LLM_API_KEY` 也可运行：意图识别使用关键词回退，研究摘要直接拼接已有证据。配置 OpenAI 兼容接口后可启用 LLM 分类和摘要。

```bash
# 初始化 SQLite 并运行 CLI 示例
python -m src.app.main

# Streamlit：交互入口与当前 session 的 trace 侧栏
streamlit run src/ui/app.py

# FastAPI：健康检查和实验性 /runs 入口
uvicorn src.app.api.server:app --reload

# 全部测试
pytest

# 离线 golden cases；任一用例失败时返回非零退出码
python -m src.app.evaluation.run_eval
```

默认数据写入 `data/app.sqlite3`，trace 同时追加到 `data/traces.jsonl`。路径可在 `.env` 中修改。

## 5 分钟 Demo

1. **启动页面（约 30 秒）**：运行 `streamlit run src/ui/app.py`，打开终端给出的本地地址。
2. **只读查询（约 1 分钟）**：输入 `600519 最新价多少`。页面返回最新可得日收盘价；侧栏可展开 `parse_intent`、`route`、`query` 及工具事件，查看参数、耗时和 token 估算。
3. **研究与审批中断（约 1 分钟）**：输入 `帮我研究 600519`。观察研究证据、模拟提案和风控结果；通过风控后流程停在人工审批节点，不会直接执行。
4. **偏好影响提案（约 1 分钟）**：在另一个终端执行下面命令，再回到页面输入 `如果合适就买 100 股 600519`。提案数量会按偏好降为 4 股，并在 `risk_notes` 留痕。

   ```bash
   python - <<'PY'
   from src.app.models.tool_schemas import MemoryWriteInput
   from src.app.tools.memory import write_memory

   write_memory(MemoryWriteInput(key="max_quantity", text="4"))
   write_memory(MemoryWriteInput(key="preferred_symbols", text="600519,AAPL"))
   PY
   ```

   `max_quantity` 限制提案数量；`preferred_symbols` 仅在用户和证据都未给出标的时决定默认标的。偏好不会放宽硬风控。
5. **超限拦截与离线评估（约 1 分 30 秒）**：输入 `全仓买入 1000 股 TSLA`，确认流程在风控节点结束。随后运行 `python -m src.app.evaluation.run_eval`，查看 15 条场景和五项指标。完整的人工批准、拒绝和防重复执行流程可运行 `pytest tests/test_paper_flow.py` 验证。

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

- 行情仅为 AkShare A 股日线，带超时和内存缓存；无实时 Level2，网络失败或空数据可能导致证据不足或风控拦截。
- RAG 需要先自行导入文档；无 API key 时使用关键词检索回退。`session_summaries` 当前提供存储与检索，不自动生成会话摘要。
- Streamlit 展示审批中断，但尚未提供审批恢复按钮；FastAPI `/runs` 也是实验入口，未提供审批恢复 API。完整闭环由图节点和自动化测试验证。
- UI 使用默认用户，无登录、权限系统或多用户管理；不提供 7×24 主动扫描、多券商聚合、语音/多模态或移动端。
- 模拟成交不代表真实市场成交，暂无现金账本、手续费、滑点或公司行动建模。
- 内存 trace 不跨进程共享；离线评估验证流程行为，不代表真实数据质量、模型质量或收益表现。

## 免责声明

本项目仅用于软件工程演示、研究和教学，**不构成任何投资建议、收益承诺或交易依据**。所有订单和持仓均为模拟数据。使用者应自行核验数据来源与结论，并遵守适用法律及市场规则；真实投资风险由使用者自行承担。
