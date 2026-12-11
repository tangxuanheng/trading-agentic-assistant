"""无感知 RAG 管线：把数据层抓取到的资讯 / 研报自动写入检索索引。

数据层在抓取成功后通过注入的 ``ingest_documents`` 回调调用本模块；应用启动时
``ensure_backfill_started`` 会在后台线程回填 SQLite 中的历史行。所有异常只记录
日志，绝不向上抛出影响行情 / 资讯接口的返回。
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any

from ..config import get_settings
from ..data.store import MarketStore, NewsRow, ReportRow
from . import rag

logger = logging.getLogger(__name__)

NEWS_KIND = "news"
REPORT_KIND = "report"
KIND_LABELS = {NEWS_KIND: "资讯", REPORT_KIND: "研报"}

_backfill_lock = threading.Lock()
_backfill_started = False


def news_document(row: NewsRow) -> tuple[str, str]:
    """把一条资讯行转成 (document_name, text)。"""
    name = f"{NEWS_KIND}:{row.id}"
    lines = [f"【{KIND_LABELS[NEWS_KIND]}】{row.title}", f"来源：{row.source}"]
    if row.published_at is not None:
        lines.append(f"发布时间：{row.published_at.isoformat()}")
    if row.symbol:
        lines.append(f"相关标的：{row.symbol}")
    if row.summary:
        lines.append(f"摘要：{row.summary}")
    return name, "\n".join(lines)


def report_document(row: ReportRow) -> tuple[str, str]:
    """把一条研报行转成 (document_name, text)。"""
    name = f"{REPORT_KIND}:{row.id}"
    lines = [f"【{KIND_LABELS[REPORT_KIND]}】{row.title}", f"标的：{row.symbol}"]
    if row.org:
        lines.append(f"机构：{row.org}")
    if row.rating:
        lines.append(f"评级：{row.rating}")
    if row.publish_date is not None:
        lines.append(f"发布日期：{row.publish_date.isoformat()}")
    if row.eps_forecast:
        lines.append(f"EPS 预测：{row.eps_forecast}")
    if row.pe_forecast:
        lines.append(f"PE 预测：{row.pe_forecast}")
    lines.append(f"来源：{row.source}")
    return name, "\n".join(lines)


def _ingest_rows(kind: str, rows: list[Any], build: Any) -> int:
    index = rag.get_index()
    written = 0
    for row in rows:
        name, text = build(row)
        published = getattr(row, "published_at", None)
        if published is None:
            publish_date = getattr(row, "publish_date", None)
            if publish_date is not None:
                published = datetime.combine(publish_date, datetime.min.time())
        try:
            written += index.ingest_text(
                name,
                text,
                kind=kind,
                symbol=getattr(row, "symbol", None),
                url=getattr(row, "url", None),
                published_at=published,
            )
        except Exception:
            logger.warning("rag ingestion failed for %s", name, exc_info=True)
    return written


def ingest_news_rows(rows: list[NewsRow]) -> int:
    return _ingest_rows(NEWS_KIND, rows, news_document)


def ingest_reports(rows: list[ReportRow]) -> int:
    return _ingest_rows(REPORT_KIND, rows, report_document)


def ingest_documents(kind: str, rows: list[Any]) -> int:
    """数据层注入的回调：按 kind 分发，受 ``rag_auto_ingest`` 开关控制。"""
    if not rows or not get_settings().rag_auto_ingest:
        return 0
    if kind == NEWS_KIND:
        return ingest_news_rows(rows)
    if kind == REPORT_KIND:
        return ingest_reports(rows)
    return 0


def backfill_documents() -> dict[str, int]:
    """回填最近 ``rag_backfill_limit`` 条资讯与研报，内容未变化时自动跳过。"""
    settings = get_settings()
    if not settings.rag_auto_ingest:
        return {}
    limit = max(int(settings.rag_backfill_limit), 0)
    if limit == 0:
        return {}

    store = MarketStore(settings.market_db_path)
    try:
        store.init_schema()
        news_rows = store.query_news(limit=limit)
        report_rows = store.query_recent_reports(limit=limit)
    except Exception:
        logger.warning("rag backfill query failed", exc_info=True)
        return {}
    finally:
        store.close()

    result = {
        NEWS_KIND: ingest_news_rows(news_rows),
        REPORT_KIND: ingest_reports(report_rows),
    }
    logger.info("rag backfill finished: %s", result)
    return result


def _run_backfill() -> None:
    try:
        backfill_documents()
    except Exception:  # pragma: no cover - 后台线程兜底
        logger.warning("rag backfill failed", exc_info=True)


def ensure_backfill_started() -> None:
    """首次调用时启动后台回填线程；重复调用无副作用。"""
    global _backfill_started
    with _backfill_lock:
        if _backfill_started:
            return
        _backfill_started = True
    threading.Thread(
        target=_run_backfill, name="rag-backfill", daemon=True
    ).start()
