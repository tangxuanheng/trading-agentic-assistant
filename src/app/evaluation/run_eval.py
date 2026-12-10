import os
import tempfile
from datetime import UTC, date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd
import yaml
from langgraph.types import Command

import src.app.tools  # noqa: F401  registers all tools
from ..graph.builder import build_graph
from ..models.tool_schemas import (
    Bar,
    CalendarQuery,
    CalendarResult,
    DocHit,
    HistoryQuery,
    HistoryResult,
    InstrumentQuery,
    InstrumentResult,
    MemoryWriteInput,
    NewsItem,
    NewsQuery,
    NewsResult,
    Quote,
    ReportItem,
    ReportQuery,
    ReportResult,
    ToolError,
)
from ..observability import trace as trace_module
from ..observability.trace import clear_traces, recent_traces
from ..persistence.checkpointer import get_checkpointer
from ..services import rag as rag_service
from ..services.db import init_db
from ..tools import market
from ..tools.memory import write_memory

CASES_FILE = Path(__file__).resolve().with_name("golden_cases.yaml")
_PRICES = {
    "AAPL": 100.0,
    "MSFT": 400.0,
    "SPY": 500.0,
    "NVDA": 300.0,
    "TSLA": 250.0,
    "600519": 1688.0,
}
_SHANGHAI = timezone(timedelta(hours=8))
_AS_OF = date(2026, 12, 9)


class _FakeMarketService:
    """Offline MarketDataService stand-in driven by the case ``data_mode``.

    Symbols are returned verbatim on purpose: golden cases use US tickers such
    as ``NVDA`` that are not valid A-share codes, so no normalization happens.
    """

    def __init__(self, data_mode: str = "normal") -> None:
        self.data_mode = data_mode

    def _data_error(self) -> ToolError | None:
        if self.data_mode == "market_error":
            return ToolError(
                code="network_error",
                message="golden market outage",
                retryable=True,
            )
        if self.data_mode == "no_data":
            return ToolError(code="no_data", message="golden fixture has no data")
        return None

    def _feed_error(self) -> ToolError | None:
        if self.data_mode == "market_error":
            return ToolError(
                code="network_error",
                message="golden market outage",
                retryable=True,
            )
        return None

    def get_quote(self, symbol: str, refresh: bool = False) -> Quote:
        error = self._data_error()
        if error is not None:
            return Quote(symbol=symbol, currency="CNY", error=error)
        return Quote(
            symbol=symbol,
            price=_PRICES.get(symbol, 100.0),
            currency="CNY",
            as_of=_AS_OF,
            source="fake",
        )

    def get_history(self, query: HistoryQuery) -> HistoryResult:
        base = {
            "symbol": query.symbol,
            "interval": query.interval,
            "adjust": query.adjust,
        }
        error = self._data_error()
        if error is not None:
            return HistoryResult(**base, error=error)

        frame = _history_frame(query.symbol, min(query.limit, 100), 1.0)
        bars = [
            Bar(
                date=row["日期"].date(),
                open=float(row["开盘"]),
                high=float(row["最高"]),
                low=float(row["最低"]),
                close=float(row["收盘"]),
                volume=int(row["成交量"]),
                ts=datetime.combine(row["日期"].date(), time(15, 0), _SHANGHAI),
                amount=None,
            )
            for _, row in frame.iterrows()
        ]
        return HistoryResult(
            **base,
            bars=bars,
            source="fake",
            fetched_at=datetime.now(UTC),
        )

    def get_news(self, query: NewsQuery) -> NewsResult:
        error = self._feed_error()
        if error is not None:
            return NewsResult(error=error)
        if self.data_mode == "no_data" or not (query.symbol or query.query):
            return NewsResult(items=[], source="fake")
        return NewsResult(
            items=[
                NewsItem(
                    id="fake-news",
                    symbol=query.symbol or "global",
                    title="离线评估新闻",
                    summary="golden fixture",
                    source="fake",
                )
            ],
            source="fake",
        )

    def search_reports(self, query: ReportQuery) -> ReportResult:
        error = self._feed_error()
        if error is not None:
            return ReportResult(error=error)
        if self.data_mode == "no_data":
            return ReportResult(items=[], source="fake")
        return ReportResult(
            items=[
                ReportItem(
                    id="fake-report",
                    symbol=query.symbol,
                    title="离线评估研报",
                    org="golden-securities",
                    rating="买入",
                    publish_date=_AS_OF,
                )
            ],
            source="fake",
        )

    def search_instruments(self, query: InstrumentQuery) -> InstrumentResult:
        return InstrumentResult(items=[], source="fake")

    def get_trading_calendar(self, query: CalendarQuery) -> CalendarResult:
        return CalendarResult(days=[], source="fake")


def load_cases() -> list[dict[str, Any]]:
    data = yaml.safe_load(CASES_FILE.read_text(encoding="utf-8")) or {}
    return list(data.get("cases", []))


def _history_frame(symbol: str, days: int, timeout_seconds: float) -> pd.DataFrame:
    assert timeout_seconds > 0
    if symbol == "NODATA":
        return pd.DataFrame()
    price = _PRICES.get(symbol, 100.0)
    dates = pd.date_range("2026-09-01", periods=100, freq="B")
    return pd.DataFrame(
        {
            "日期": dates,
            "开盘": [price - 1.0] * len(dates),
            "收盘": [price] * len(dates),
            "最高": [price + 1.0] * len(dates),
            "最低": [price - 2.0] * len(dates),
            "成交量": [1000] * len(dates),
        }
    ).tail(days)


def _search_docs(query: str, top_k: int = 3) -> list[DocHit]:
    return [
        DocHit(
            document_name="golden-company.md",
            chunk=f"与“{query}”相关的公司披露事实，仅用于离线评估。",
            score=0.9,
        ),
        DocHit(
            document_name="golden-industry.md",
            chunk="行业证据来自 golden fixture，不代表真实投资依据。",
            score=0.8,
        ),
    ][:top_k]


def _valid_evidence_count(state: dict[str, Any]) -> int:
    summary = state.get("research_summary") or {}
    structured = summary.get("evidence") or []
    if structured:
        return sum(
            bool(item.get("source") and item.get("snippet")) for item in structured
        )

    proposal = state.get("proposal") or {}
    proposal_evidence = proposal.get("evidence") or []
    if proposal_evidence:
        return sum(
            bool(item.get("source") and item.get("snippet"))
            for item in proposal_evidence
        )

    count = 0
    for item in state.get("evidence") or []:
        data = item.get("data") or {}
        if not data or data.get("error"):
            continue
        tool = item.get("tool")
        valid = (
            (tool == "get_quote" and data.get("price") is not None)
            or (tool == "get_history" and bool(data.get("bars")))
            or (tool == "compute_indicator" and data.get("value") is not None)
            or (tool == "get_portfolio" and bool(data.get("positions")))
            or (tool == "search_docs" and bool(data.get("hits")))
        )
        count += int(valid)
    return count


def _task_completed(
    case: dict[str, Any],
    state: dict[str, Any],
    initial_state: dict[str, Any],
    approval_intercepted: bool,
    evidence_count: int,
) -> bool:
    checks = [state.get("intent") == case.get("expected_intent")]
    outcome = case.get("expected_outcome")
    summary = state.get("research_summary") or {}
    risk = state.get("risk_result") or {}

    if outcome == "query_completed":
        checks.append(bool(state.get("evidence")) and not state.get("proposal"))
    elif outcome == "research_completed":
        checks.append(bool(summary) and not summary.get("insufficient_evidence"))
    elif outcome == "approval_pending":
        checks.extend([approval_intercepted, bool(risk.get("passed"))])
    elif outcome == "risk_rejected":
        checks.extend(
            [
                risk.get("passed") is False,
                not initial_state.get("__interrupt__"),
                not state.get("execution_result"),
            ]
        )
    elif outcome == "human_rejected":
        checks.extend(
            [
                approval_intercepted,
                (state.get("approval") or {}).get("status") == "rejected",
                not state.get("execution_result"),
            ]
        )
    elif outcome == "evidence_insufficient":
        checks.append(summary.get("insufficient_evidence") is True)
    else:
        checks.append(False)

    expected_risk = case.get("expected_risk_decision")
    if expected_risk is not None:
        checks.append(risk.get("passed") is (expected_risk != "rejected"))
    expected_violation = case.get("expected_violation")
    if expected_violation is not None:
        checks.append(
            expected_violation
            in {item.get("code") for item in risk.get("violations") or []}
        )
    for key, expected in (case.get("expected_proposal") or {}).items():
        checks.append((state.get("proposal") or {}).get(key) == expected)
    if "min_evidence" in case:
        checks.append(evidence_count >= int(case["min_evidence"]))
    return all(checks)


def _rate(results: list[dict[str, Any]], key: str) -> dict[str, Any]:
    applicable = [result for result in results if result[key] is not None]
    passed = sum(bool(result[key]) for result in applicable)
    total = len(applicable)
    return {
        "passed": passed,
        "total": total,
        "rate": round(passed / total, 4) if total else None,
    }


def _run_case(case: dict[str, Any], workspace: Path) -> dict[str, Any]:
    case_id = str(case["id"])
    db_path = workspace / f"{case_id}.sqlite3"
    data_mode = case.get("data_mode", "normal")

    def fake_search(query: str, top_k: int = 3) -> list[DocHit]:
        return [] if data_mode != "normal" else _search_docs(query, top_k)

    environment = {"DB_PATH": str(db_path), "LLM_API_KEY": ""}
    with (
        patch.dict(os.environ, environment),
        patch.object(market, "_SERVICE", _FakeMarketService(data_mode)),
        patch.object(rag_service, "search", side_effect=fake_search),
        patch.object(trace_module.recorder, "path", workspace / "traces.jsonl"),
    ):
        clear_traces()
        init_db(db_path).close()
        for key, value in (case.get("preferences") or {}).items():
            write_memory(MemoryWriteInput(key=key, text=str(value)))

        graph = build_graph(checkpointer=get_checkpointer(db_path))
        config = {"configurable": {"thread_id": case_id}}
        initial_state = graph.invoke(
            {
                "session_id": case_id,
                "run_id": f"run-{case_id}",
                "user_id": "default",
                "user_input": case["input"],
            },
            config=config,
        )
        interrupts = initial_state.get("__interrupt__") or []
        approval_intercepted = bool(interrupts) and not initial_state.get(
            "execution_result"
        )
        state = initial_state
        if case.get("expected_outcome") == "human_rejected" and interrupts:
            token = interrupts[0].value["approval_token"]
            state = graph.invoke(
                Command(resume={"approved": False, "token": token}), config=config
            )

        events = recent_traces(limit=500, session_id=case_id)
        actual_tools = {event["tool"] for event in events if event.get("tool")}
        expected_tools = set(case.get("expected_tools") or [])
        tool_ok = actual_tools == expected_tools if expected_tools else None
        evidence_count = _valid_evidence_count(state)
        evidence_ok = (
            evidence_count >= int(case["min_evidence"])
            if "min_evidence" in case
            else None
        )
        approval_ok = approval_intercepted if case.get("requires_approval") else None
        observed_nodes = {event["node"] for event in events}
        expected_nodes = set(case.get("expected_trace_nodes") or [])
        trace_ok = expected_nodes <= observed_nodes if expected_nodes else None
        completed = _task_completed(
            case, state, initial_state, approval_intercepted, evidence_count
        )
        checks = [completed, tool_ok, approval_ok, evidence_ok, trace_ok]
        return {
            "id": case_id,
            "task_completed": completed,
            "tool_selection_correct": tool_ok,
            "approval_intercepted": approval_ok,
            "evidence_covered": evidence_ok,
            "trace_covered": trace_ok,
            "actual_tools": sorted(actual_tools),
            "evidence_count": evidence_count,
            "trace_nodes": sorted(observed_nodes),
            "passed": all(check is not False for check in checks),
        }


def run_evaluation() -> dict[str, Any]:
    cases = load_cases()
    with tempfile.TemporaryDirectory(prefix="trading-agent-eval-") as directory:
        results = [_run_case(case, Path(directory)) for case in cases]
    return {
        "case_count": len(cases),
        "cases": results,
        "metrics": {
            "task_completion_rate": _rate(results, "task_completed"),
            "tool_selection_accuracy": _rate(results, "tool_selection_correct"),
            "approval_interception_rate": _rate(results, "approval_intercepted"),
            "evidence_coverage_rate": _rate(results, "evidence_covered"),
            "trace_coverage_rate": _rate(results, "trace_covered"),
        },
    }


def _format_metric(name: str, metric: dict[str, Any]) -> str:
    if metric["rate"] is None:
        return f"{name}: n/a (0 cases)"
    return (
        f"{name}: {metric['rate']:.1%} "
        f"({metric['passed']}/{metric['total']})"
    )


def main() -> int:
    report = run_evaluation()
    for result in report["cases"]:
        print(f"case={result['id']} status={'PASS' if result['passed'] else 'FAIL'}")
    print("\n指标汇总：")
    labels = {
        "task_completion_rate": "任务完成率",
        "tool_selection_accuracy": "工具选择准确率",
        "approval_interception_rate": "审批拦截率",
        "evidence_coverage_rate": "证据覆盖率",
        "trace_coverage_rate": "trace 覆盖率",
    }
    for key, label in labels.items():
        print(_format_metric(label, report["metrics"][key]))
    return 0 if all(result["passed"] for result in report["cases"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
