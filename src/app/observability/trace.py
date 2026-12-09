import json
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path
from threading import RLock
from typing import Any, ParamSpec, TypeVar

from ..config import get_settings

P = ParamSpec("P")
R = TypeVar("R")

_SUMMARY_LIMIT = 600
_BUFFER_SIZE = 2000


@dataclass
class TraceEvent:
    node: str
    session_id: str | None = None
    tool: str | None = None
    input_summary: str = ""
    output_summary: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0
    error: str | None = None
    token_estimate: int = 0
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def summarize(value: Any, limit: int = _SUMMARY_LIMIT) -> str:
    """Return a truncated, JSON-safe text summary of an arbitrary value."""
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    if len(text) > limit:
        return text[:limit] + f"...<+{len(text) - limit} chars>"
    return text


_CURRENT_SESSION: ContextVar[str | None] = ContextVar("trace_session_id", default=None)


@contextmanager
def trace_session(session_id: str) -> Iterator[None]:
    """Associate node and nested tool events with one UI/API session."""
    token = _CURRENT_SESSION.set(session_id)
    try:
        yield
    finally:
        _CURRENT_SESSION.reset(token)


class MemoryTraceCollector:
    """Thread-safe bounded trace storage with optional session filtering."""

    def __init__(self, max_events: int = _BUFFER_SIZE) -> None:
        self._events: deque[TraceEvent] = deque(maxlen=max_events)
        self._max_events = max_events
        self._lock = RLock()

    def append(self, event: TraceEvent) -> None:
        with self._lock:
            self._events.append(event)

    def list(self, session_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        with self._lock:
            events = [
                event
                for event in self._events
                if session_id is None or event.session_id == session_id
            ]
            return [asdict(event) for event in events[-limit:]]

    def clear(self, session_id: str | None = None) -> None:
        with self._lock:
            if session_id is None:
                self._events.clear()
            else:
                self._events = deque(
                    (
                        event
                        for event in self._events
                        if event.session_id != session_id
                    ),
                    maxlen=self._max_events,
                )


collector = MemoryTraceCollector()


class TraceRecorder:
    def __init__(self, path: Path) -> None:
        self.path = path

    def append(self, event: TraceEvent) -> None:
        collector.append(event)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(asdict(event), ensure_ascii=False, default=str) + "\n")


recorder = TraceRecorder(get_settings().trace_log_path)


@contextmanager
def span(
    node: str,
    *,
    tool: str | None = None,
    params: dict[str, Any] | None = None,
) -> Iterator[None]:
    started = time.perf_counter()
    error: str | None = None
    try:
        yield
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        payload = params or {}
        recorder.append(
            TraceEvent(
                node=node,
                session_id=_CURRENT_SESSION.get(),
                tool=tool,
                params=payload,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                error=error,
                token_estimate=estimate_tokens(
                    json.dumps(payload, ensure_ascii=False, default=str)
                ),
            )
        )


def traced(name: str, *, tool: str | None = None) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorator that records node name, duration, and input/output summaries."""

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            state = args[0] if args else None
            session_id = state.get("session_id") if isinstance(state, dict) else None
            session_token = (
                _CURRENT_SESSION.set(session_id) if session_id is not None else None
            )
            started = time.perf_counter()
            input_summary = summarize(args[0] if args else kwargs)
            output_summary = ""
            error: str | None = None
            try:
                result = func(*args, **kwargs)
                output_summary = summarize(result)
                return result
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                try:
                    recorder.append(
                        TraceEvent(
                            node=name,
                            session_id=_CURRENT_SESSION.get(),
                            tool=tool,
                            input_summary=input_summary,
                            output_summary=output_summary,
                            duration_ms=round(
                                (time.perf_counter() - started) * 1000, 2
                            ),
                            error=error,
                            token_estimate=estimate_tokens(
                                input_summary + output_summary
                            ),
                        )
                    )
                finally:
                    if session_token is not None:
                        _CURRENT_SESSION.reset(session_token)

        return wrapper

    return decorator


def recent_traces(
    limit: int = 50, session_id: str | None = None
) -> list[dict[str, Any]]:
    return collector.list(session_id=session_id, limit=limit)


def clear_traces(session_id: str | None = None) -> None:
    collector.clear(session_id=session_id)
