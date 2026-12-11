"""Streamlit 前端：模拟盘投研交易终端的深色工作台。"""

import html
import sys
import uuid
from pathlib import Path
from typing import Any

import streamlit as st
from langgraph.types import Command

# `streamlit run src/ui/app.py` 只会把 src/ui 放入 sys.path，
# 这里补上项目根目录，保证 `import src.app.*` 可用。
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import src.app.tools  # noqa: F401, E402  导入即注册全部工具
from src.app.config import get_settings
from src.app.graph.builder import build_graph
from src.app.observability.trace import clear_traces, recent_traces, trace_session
from src.app.persistence.checkpointer import get_checkpointer
from src.app.risk.rules import DEFAULT_LIMITS
from src.app.services.db import init_db
from src.app.services.rag_pipeline import ensure_backfill_started
from src.app.tools.registry import invoke

st.set_page_config(
    page_title="Paper Desk · 模拟盘投研交易终端",
    layout="wide",
    initial_sidebar_state="expanded",
)

INTENT_LABELS = {
    "query": "只读查询",
    "research": "标的研究",
    "propose": "交易提案",
    "review": "复核",
}
SIDE_LABELS = {"buy": "买入", "sell": "卖出"}
STATUS_LABELS = {
    "proposed": "待审批",
    "approved": "已批准",
    "rejected": "已拒绝",
    "executed": "已执行",
}

CSS = """
<style>
:root {
  --bg: #070b10;
  --bg-soft: #0b1118;
  --panel: #101722;
  --panel-soft: #0d131c;
  --line: #1d2836;
  --line-strong: #2a3a4e;
  --text: #e8eef7;
  --muted: #8a9bb2;
  --faint: #5c6f88;
  --accent: #38bdf8;
  --accent-2: #22d3ee;
  --green: #2dd4a7;
  --red: #f26d6d;
  --amber: #f5b544;
}

html, body,
[data-testid="stAppViewContainer"],
[data-testid="stMain"] {
  background: var(--bg) !important;
}

.stApp {
  background:
    radial-gradient(1100px 520px at 12% -8%, rgba(56, 189, 248, 0.10), transparent 60%),
    radial-gradient(900px 480px at 88% -12%, rgba(45, 212, 167, 0.08), transparent 55%),
    var(--bg);
  color: var(--text);
}

[data-testid="stBottom"],
[data-testid="stBottomBlockContainer"] {
  background: linear-gradient(180deg, rgba(7, 11, 16, 0) 0%, var(--bg) 38%) !important;
  border-top: none !important;
}

[data-testid="stBottom"] > div {
  background: var(--bg) !important;
}

[data-testid="stCodeBlock"],
[data-testid="stCode"] {
  background: #0b1118 !important;
  border: 1px solid var(--line) !important;
  border-radius: 10px !important;
}

[data-testid="stCodeBlock"] pre,
[data-testid="stCode"] pre,
.stCode pre {
  background: transparent !important;
}

#MainMenu, footer, header[data-testid="stHeader"] {
  visibility: hidden;
  height: 0;
}

.block-container {
  max-width: 1480px;
  padding-top: 1.4rem;
  padding-bottom: 7rem;
}

[data-testid="stSidebar"] {
  background: linear-gradient(180deg, #0a1017 0%, #080d13 100%);
  border-right: 1px solid var(--line);
}

[data-testid="stSidebar"] .block-container {
  padding-top: 1rem;
}

h1, h2, h3, h4 {
  color: var(--text);
  letter-spacing: -0.01em;
}

p, li, span, label {
  color: var(--text);
}

.mono, code {
  font-family: "JetBrains Mono", "SFMono-Regular", ui-monospace, Menlo, monospace;
}

.hero {
  position: relative;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 18px;
  padding: 22px 26px;
  margin-bottom: 16px;
  background:
    linear-gradient(120deg, rgba(56, 189, 248, 0.09), rgba(45, 212, 167, 0.04) 45%, transparent 75%),
    var(--panel-soft);
}

.hero::after {
  content: "";
  position: absolute;
  inset: 0;
  background-image:
    linear-gradient(rgba(56, 189, 248, 0.045) 1px, transparent 1px),
    linear-gradient(90deg, rgba(56, 189, 248, 0.045) 1px, transparent 1px);
  background-size: 30px 30px;
  -webkit-mask-image: linear-gradient(90deg, transparent 35%, black 100%);
  mask-image: linear-gradient(90deg, transparent 35%, black 100%);
  pointer-events: none;
}

.brand-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.brand-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--green);
  box-shadow: 0 0 0 0 rgba(45, 212, 167, 0.5);
  animation: pulse 2.4s infinite;
}

@keyframes pulse {
  0% { box-shadow: 0 0 0 0 rgba(45, 212, 167, 0.45); }
  70% { box-shadow: 0 0 0 10px rgba(45, 212, 167, 0); }
  100% { box-shadow: 0 0 0 0 rgba(45, 212, 167, 0); }
}

.brand {
  font-family: "JetBrains Mono", ui-monospace, monospace;
  font-size: 12px;
  letter-spacing: 0.22em;
  color: var(--accent-2);
}

.hero-tag {
  margin-left: auto;
  font-family: "JetBrains Mono", ui-monospace, monospace;
  font-size: 11px;
  color: var(--muted);
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  padding: 3px 10px;
}

.hero h1 {
  margin: 0 0 6px;
  font-size: 27px;
  line-height: 1.25;
}

.hero p {
  margin: 0;
  color: var(--muted);
  font-size: 13.5px;
  max-width: 760px;
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 14px;
}

.chip {
  font-size: 11.5px;
  color: var(--muted);
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.016);
  border-radius: 999px;
  padding: 4px 11px;
}

.chip strong {
  color: var(--accent);
  font-weight: 500;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
  margin: 0 0 18px;
}

.kpi {
  border: 1px solid var(--line);
  border-radius: 13px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.018), transparent);
  padding: 12px 14px;
}

.kpi span {
  display: block;
  font-size: 11px;
  color: var(--faint);
  font-family: ui-monospace, monospace;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  margin-bottom: 6px;
}

.kpi strong {
  display: block;
  font-size: 17px;
  font-weight: 600;
  letter-spacing: -0.01em;
}

.kpi em {
  display: block;
  margin-top: 3px;
  font-size: 11px;
  color: var(--faint);
  font-style: normal;
}

.up { color: var(--green) !important; }
.down { color: var(--red) !important; }
.warn { color: var(--amber) !important; }
.info { color: var(--accent) !important; }
.muted { color: var(--muted) !important; }

.card {
  border: 1px solid var(--line);
  border-radius: 15px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.018), transparent 55%), var(--panel-soft);
  padding: 16px 18px;
  margin: 10px 0 14px;
  transition: border-color 0.2s ease;
}

.card:hover {
  border-color: var(--line-strong);
}

.card-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}

.card-head h3 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--muted);
}

.tag {
  display: inline-flex;
  align-items: center;
  font-family: ui-monospace, monospace;
  font-size: 10.5px;
  letter-spacing: 0.04em;
  border-radius: 999px;
  padding: 3px 9px;
  border: 1px solid var(--line-strong);
  color: var(--muted);
  white-space: nowrap;
}

.tag.info { color: var(--accent); border-color: rgba(56, 189, 248, 0.35); background: rgba(56, 189, 248, 0.08); }
.tag.ok { color: var(--green); border-color: rgba(45, 212, 167, 0.35); background: rgba(45, 212, 167, 0.08); }
.tag.bad { color: var(--red); border-color: rgba(242, 109, 109, 0.35); background: rgba(242, 109, 109, 0.08); }
.tag.warn { color: var(--amber); border-color: rgba(245, 181, 68, 0.35); background: rgba(245, 181, 68, 0.08); }
.tag.auto { margin-left: auto; }

.quote-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(215px, 1fr));
  gap: 10px;
}

.quote {
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 13px 14px 8px;
  background: rgba(7, 11, 16, 0.55);
}

.quote-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
}

.quote .sym {
  font-family: ui-monospace, monospace;
  font-size: 13px;
  letter-spacing: 0.08em;
  color: var(--muted);
}

.quote .chg {
  font-family: ui-monospace, monospace;
  font-size: 12px;
}

.quote .price {
  font-family: ui-monospace, monospace;
  font-size: 27px;
  font-weight: 600;
  margin-top: 4px;
  letter-spacing: -0.02em;
}

.quote .ccy {
  font-size: 11px;
  color: var(--faint);
  margin-left: 6px;
  font-weight: 400;
}

.quote-meta {
  font-family: ui-monospace, monospace;
  font-size: 10.5px;
  color: var(--faint);
  margin-top: 2px;
}

.spark {
  width: 100%;
  height: 42px;
  display: block;
  margin-top: 6px;
}

.summary {
  color: #cbd8e8;
  font-size: 14px;
  line-height: 1.75;
  margin: 0 0 12px;
}

.ev-list {
  display: grid;
  gap: 8px;
}

.ev {
  border-left: 2px solid var(--line-strong);
  padding: 4px 0 4px 12px;
}

.ev-top {
  display: flex;
  align-items: center;
  gap: 10px;
  justify-content: space-between;
}

.ev .src {
  font-size: 11px;
  color: var(--accent);
  letter-spacing: 0.02em;
}

.ev p {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: var(--muted);
  line-height: 1.65;
}

.conf {
  flex: 0 0 64px;
  height: 4px;
  border-radius: 99px;
  background: #1a2431;
  overflow: hidden;
}

.conf i {
  display: block;
  height: 100%;
  background: linear-gradient(90deg, #0ea5e9, #22d3ee);
}

.conf-num {
  font-family: ui-monospace, monospace;
  font-size: 10.5px;
  color: var(--faint);
  margin-left: 6px;
}

.gap {
  margin-top: 10px;
  padding: 8px 11px;
  border: 1px dashed rgba(245, 181, 68, 0.35);
  border-radius: 9px;
  color: var(--amber);
  font-size: 11.5px;
  background: rgba(245, 181, 68, 0.05);
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(132px, 1fr));
  gap: 9px;
}

.metric {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 9px 11px;
  background: rgba(7, 11, 16, 0.4);
}

.metric span {
  display: block;
  font-size: 10.5px;
  color: var(--faint);
  margin-bottom: 4px;
}

.metric strong {
  display: block;
  font-family: ui-monospace, monospace;
  font-size: 15px;
  font-weight: 600;
}

.metric em {
  display: block;
  font-style: normal;
  font-size: 10px;
  color: var(--faint);
  margin-top: 2px;
}

.notes {
  margin: 12px 0 0;
  padding: 0;
  list-style: none;
  display: grid;
  gap: 6px;
}

.notes li {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
  padding-left: 14px;
  position: relative;
}

.notes li::before {
  content: "";
  position: absolute;
  left: 2px;
  top: 7px;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--line-strong);
}

.violation {
  border: 1px solid rgba(242, 109, 109, 0.28);
  background: rgba(242, 109, 109, 0.06);
  border-radius: 10px;
  padding: 10px 12px;
  margin-top: 8px;
}

.violation .code {
  font-family: ui-monospace, monospace;
  font-size: 10.5px;
  color: var(--red);
  letter-spacing: 0.04em;
}

.violation p {
  margin: 3px 0 0;
  font-size: 12px;
  color: #e7b9b9;
  line-height: 1.6;
}

.pending-card {
  border-color: rgba(245, 181, 68, 0.35);
  box-shadow: inset 0 0 0 1px rgba(245, 181, 68, 0.06);
}

.action-hint {
  font-size: 12px;
  color: var(--muted);
  margin: 2px 0 10px;
}

.token-line {
  margin-top: 10px;
  font-family: ui-monospace, monospace;
  font-size: 10.5px;
  color: var(--faint);
}

.reply {
  color: #dbe6f3;
  font-size: 14px;
  line-height: 1.75;
  margin-bottom: 4px;
}

.side-title {
  font-family: ui-monospace, monospace;
  font-size: 11px;
  letter-spacing: 0.16em;
  text-transform: uppercase;
  color: var(--faint);
  margin: 20px 0 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--line);
}

.pos-row, .pref-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 0;
  border-bottom: 1px dashed rgba(29, 40, 54, 0.75);
  font-size: 12px;
}

.pos-row .sym, .pref-row .key {
  font-family: ui-monospace, monospace;
  color: var(--accent);
}

.pos-row .meta, .pref-row .val {
  color: var(--muted);
  font-size: 11px;
  text-align: right;
}

.side-note {
  font-size: 11.5px;
  color: var(--faint);
  line-height: 1.7;
}

.empty-intro {
  border: 1px dashed var(--line-strong);
  border-radius: 15px;
  padding: 18px 20px 16px;
  margin: 2px 0 12px;
  background: rgba(16, 23, 34, 0.32);
}

.empty-kicker {
  font-family: ui-monospace, monospace;
  font-size: 10.5px;
  letter-spacing: 0.2em;
  color: var(--accent-2);
}

.empty-intro h2 {
  margin: 7px 0 4px;
  font-size: 18px;
}

.empty-intro p {
  margin: 0;
  font-size: 12.5px;
  color: var(--muted);
}

.ex-card {
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 12px 14px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.02), transparent), var(--panel-soft);
  min-height: 96px;
}

.ex-card span {
  font-family: ui-monospace, monospace;
  font-size: 10px;
  letter-spacing: 0.1em;
  color: var(--faint);
}

.ex-card strong {
  display: block;
  font-size: 13px;
  margin: 5px 0 3px;
  color: var(--text);
  font-weight: 600;
  line-height: 1.5;
}

.ex-card em {
  font-style: normal;
  font-size: 11px;
  color: var(--muted);
}

.session-id {
  background: #0b1118;
  border: 1px solid var(--line);
  border-radius: 9px;
  padding: 8px 10px;
  font-size: 11.5px;
  color: var(--accent-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.footer-note {
  font-size: 11px;
  color: var(--faint);
  line-height: 1.7;
  border-top: 1px solid var(--line);
  margin-top: 18px;
  padding-top: 12px;
}

[data-testid="stChatMessage"] {
  background: rgba(16, 23, 34, 0.55);
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 12px 16px;
  margin-bottom: 10px;
}

[data-testid="stChatMessage"] p {
  font-size: 14px;
}

[data-testid="stChatInput"] {
  background: transparent;
}

[data-testid="stChatInput"] > div {
  background: var(--panel) !important;
  border: 1px solid var(--line-strong) !important;
  border-radius: 13px !important;
}

[data-testid="stChatInput"] textarea {
  background: transparent !important;
  color: var(--text) !important;
  border: none !important;
  box-shadow: none !important;
}

[data-testid="stChatInput"] textarea::placeholder {
  color: var(--faint) !important;
}

[data-testid="stChatInputSubmitButton"] {
  background: rgba(56, 189, 248, 0.12) !important;
  color: var(--accent) !important;
  border: 1px solid rgba(56, 189, 248, 0.25) !important;
}

.quote .price,
.metric strong,
.kpi strong,
.ex-card strong {
  color: var(--text);
}

[data-testid="stTextInputRootElement"] {
  background: #0b1118 !important;
  border: 1px solid var(--line-strong) !important;
  border-radius: 9px !important;
}

[data-testid="stTextInputRootElement"] input {
  background: transparent !important;
  color: var(--text) !important;
}

[data-testid="stTextInputRootElement"] input::placeholder {
  color: var(--faint) !important;
}

[data-testid="stFormSubmitButton"] button,
button[data-testid="stBaseButton-secondaryFormSubmit"] {
  background: #131c27 !important;
  color: var(--text) !important;
  border: 1px solid var(--line-strong) !important;
}

[data-testid="stExpander"] summary {
  background: transparent !important;
  color: var(--muted) !important;
}

[data-testid="stExpander"] summary:hover {
  background: rgba(56, 189, 248, 0.05) !important;
}

[data-testid="stExpander"] summary * {
  color: var(--muted) !important;
}

.react-json-view,
.react-json-view * {
  background-color: transparent !important;
}

.react-json-view {
  background: #0b1118 !important;
  border: 1px solid var(--line) !important;
  border-radius: 8px !important;
}

.react-json-view * {
  color: #b9c7d8 !important;
}

.react-json-view .object-key,
.react-json-view .object-key * {
  color: #7dd3fc !important;
}

.react-json-view .string-value { color: #a7f3d0 !important; }
.react-json-view .number-value { color: #fbbf24 !important; }
.react-json-view .boolean-value,
.react-json-view .null-value { color: #f9a8d4 !important; }
.react-json-view svg { fill: #8a9bb2 !important; }

.stButton > button {
  border-radius: 10px;
  border: 1px solid var(--line-strong);
  background: #131c27;
  color: var(--text);
  font-size: 12.5px;
  transition: border-color 0.15s ease, transform 0.15s ease;
}

.stButton > button:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.stButton > button[kind="primary"],
.stButton > button[data-testid="stBaseButton-primary"] {
  background: linear-gradient(135deg, #0ea5e9, #22d3ee);
  border: none;
  color: #04121c;
  font-weight: 650;
}

.stButton > button[kind="primary"]:hover,
.stButton > button[data-testid="stBaseButton-primary"]:hover {
  color: #04121c;
  transform: translateY(-1px);
}

[data-testid="stExpander"] {
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(13, 19, 28, 0.6);
}

@media (max-width: 1100px) {
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
"""

st.markdown(CSS, unsafe_allow_html=True)


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _num(value: Any, digits: int = 2) -> str:
    if value is None:
        return "--"
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return _esc(value)


def _pct(value: Any, digits: int = 1) -> str:
    if value is None:
        return "--"
    try:
        return f"{float(value) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "--"


def _tag(text: Any, tone: str = "", extra: str = "") -> str:
    return f'<span class="tag {tone} {extra}">{_esc(text)}</span>'


def _metric(
    label: str, value: Any, hint: str = "", value_class: str = ""
) -> str:
    hint_html = f"<em>{_esc(hint)}</em>" if hint else ""
    class_attr = f' class="{value_class}"' if value_class else ""
    return (
        '<div class="metric">'
        f"<span>{_esc(label)}</span>"
        f"<strong{class_attr}>{_esc(value)}</strong>{hint_html}"
        "</div>"
    )


def _sparkline(closes: list[float]) -> str:
    if len(closes) < 2:
        return ""
    width, height = 180.0, 42.0
    low, high = min(closes), max(closes)
    span = high - low or 1.0
    step = width / (len(closes) - 1)
    points = [
        (index * step, height - 4 - (close - low) / span * (height - 8))
        for index, close in enumerate(closes)
    ]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    area = f"0,{height:.0f} " + line + f" {width:.0f},{height:.0f}"
    rising = closes[-1] >= closes[0]
    stroke = "#2dd4a7" if rising else "#f26d6d"
    fill = "rgba(45,212,167,0.15)" if rising else "rgba(242,109,109,0.15)"
    return (
        f'<svg class="spark" viewBox="0 0 {width:.0f} {height:.0f}" '
        'preserveAspectRatio="none">'
        f'<polygon points="{area}" fill="{fill}"/>'
        f'<polyline points="{line}" fill="none" stroke="{stroke}" '
        'stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>'
        "</svg>"
    )


def _collect_market(state: dict) -> tuple[dict[str, dict], dict[str, list[dict]]]:
    quotes: dict[str, dict] = {}
    history: dict[str, list[dict]] = {}
    for item in state.get("evidence") or []:
        tool = item.get("tool")
        data = item.get("data") or {}
        symbol = str(item.get("symbol") or data.get("symbol") or "").upper()
        if tool == "get_quote" and data.get("price") is not None and symbol:
            quotes.setdefault(
                symbol,
                {
                    "symbol": symbol,
                    "price": data.get("price"),
                    "currency": data.get("currency"),
                    "as_of": data.get("as_of"),
                },
            )
        elif tool == "get_history" and data.get("bars") and symbol:
            if len(data["bars"]) > len(history.get(symbol, [])):
                history[symbol] = data["bars"]

    for symbol, bars in history.items():
        if symbol not in quotes and bars:
            quotes[symbol] = {
                "symbol": symbol,
                "price": bars[-1].get("close"),
                "currency": None,
                "as_of": bars[-1].get("date"),
            }
    return quotes, history


def _data_gaps(state: dict) -> list[str]:
    gaps: list[str] = []
    for item in state.get("evidence") or []:
        if item.get("error"):
            gaps.append(f"{item.get('tool')}: {item.get('error')}")
    return gaps[:3]


# --------------------------------------------------------------------------- #
# 数据加载
# --------------------------------------------------------------------------- #
@st.cache_resource
def _get_graph():
    settings = get_settings()
    init_db(settings.db_path).close()
    ensure_backfill_started()
    return build_graph(checkpointer=get_checkpointer(settings.db_path))


def _load_portfolio() -> list[dict]:
    try:
        result = invoke("get_portfolio", {"account_id": "paper"})
        return result.model_dump(mode="json").get("positions") or []
    except Exception:
        return []


def _load_preferences() -> dict[str, str]:
    try:
        result = invoke(
            "retrieve_memory",
            {
                "query": "",
                "top_k": 20,
                "memory_type": "user_preferences",
                "user_id": "default",
            },
        )
        items = result.model_dump(mode="json").get("items") or []
        return {item["key"]: item["text"] for item in items}
    except Exception:
        return {}


# --------------------------------------------------------------------------- #
# 会话状态
# --------------------------------------------------------------------------- #
if "session_id" not in st.session_state:
    st.session_state.session_id = f"ui-{uuid.uuid4().hex[:8]}"
if "messages" not in st.session_state:
    st.session_state.messages = []


def _snapshot(state: dict) -> dict:
    keys = (
        "intent",
        "evidence",
        "research_summary",
        "proposal",
        "risk_result",
        "approval",
        "execution_result",
        "tool_traces",
        "error",
    )
    return {key: state.get(key) for key in keys if state.get(key) is not None}


def _interrupt_payload(state: dict) -> dict | None:
    interrupts = state.get("__interrupt__") or []
    if not interrupts:
        return None
    value = getattr(interrupts[0], "value", None) or {}
    return {
        "token": value.get("approval_token"),
        "proposal": value.get("proposal") or {},
        "risk_result": value.get("risk_result") or {},
    }


def _format_reply(state: dict, pending: dict | None) -> str:
    if pending:
        proposal = pending.get("proposal") or {}
        return (
            "提案已通过硬风控，流程停在人工审批节点："
            f"{proposal.get('symbol', '--')} "
            f"{SIDE_LABELS.get(proposal.get('side', ''), proposal.get('side', ''))} "
            f"{proposal.get('quantity', '--')} 股。请在下方的审批卡片中确认。"
        )

    execution = state.get("execution_result") or {}
    if execution:
        proposal = state.get("proposal") or {}
        if execution.get("status") == "filled":
            return (
                "模拟成交完成："
                f"{proposal.get('symbol', '--')} "
                f"{execution.get('filled_qty', '--')} 股 "
                f"@ {_num(execution.get('price'))}，"
                f"订单号 {execution.get('order_id') or '--'}。"
            )
        return f"未执行模拟订单：{execution.get('reason') or execution.get('status')}。"

    approval = state.get("approval") or {}
    if approval.get("status") == "rejected":
        return f"人工审批未通过：{approval.get('reason') or '已拒绝'}。"

    risk_result = state.get("risk_result") or {}
    if risk_result and not risk_result.get("passed"):
        reasons = "；".join(
            item.get("message", "") for item in risk_result.get("violations") or []
        )
        return f"提案已被风控拦截：{reasons or '未通过风险检查'}。"

    proposal = state.get("proposal") or {}
    if proposal:
        return (
            "已生成模拟盘提案："
            f"{proposal.get('symbol', '--')} "
            f"{SIDE_LABELS.get(proposal.get('side', ''), proposal.get('side', ''))} "
            f"{proposal.get('quantity', '--')} 股，等待风控校验。"
        )

    research = state.get("research_summary") or {}
    if research.get("summary"):
        return str(research["summary"])

    quotes, _ = _collect_market(state)
    if quotes:
        first = next(iter(quotes.values()))
        return (
            f"{first.get('symbol', '--')} 最新可得日收盘价 "
            f"{_num(first.get('price'))}，数据仅用于模拟演示。"
        )

    for item in state.get("evidence") or []:
        if item.get("tool") != "get_portfolio":
            continue
        positions = (item.get("data") or {}).get("positions") or []
        if not positions:
            return "模拟账户当前没有持仓。"
        detail = "；".join(
            f"{position.get('symbol')} {position.get('qty')} 股"
            for position in positions
        )
        return f"模拟持仓共 {len(positions)} 个标的：{detail}。"

    return f"查询完成，返回 {len(state.get('evidence') or [])} 条结果。"


def _assistant_message(state: dict, run_id: str) -> dict:
    pending = _interrupt_payload(state)
    return {
        "role": "assistant",
        "content": _format_reply(state, pending),
        "state": _snapshot(state),
        "pending": pending,
        "run_id": run_id,
    }


# --------------------------------------------------------------------------- #
# 结果渲染
# --------------------------------------------------------------------------- #
def _render_quotes(state: dict) -> None:
    quotes, history = _collect_market(state)
    if not quotes:
        return

    cards: list[str] = []
    for symbol, quote in quotes.items():
        bars = history.get(symbol) or []
        closes = [float(bar["close"]) for bar in bars if bar.get("close") is not None]
        change = None
        if len(closes) >= 2 and closes[0]:
            change = (closes[-1] - closes[0]) / closes[0]
        change_html = ""
        if change is not None:
            tone = "up" if change >= 0 else "down"
            change_html = f'<span class="chg {tone}">{change * 100:+.2f}%</span>'
        currency = quote.get("currency") or ""
        cards.append(
            '<div class="quote">'
            f'<div class="quote-top"><span class="sym">{_esc(symbol)}</span>{change_html}</div>'
            f'<div class="price">{_num(quote.get("price"))}'
            f'<span class="ccy">{_esc(currency)}</span></div>'
            f'<div class="quote-meta">as_of {_esc(quote.get("as_of") or "--")}</div>'
            f"{_sparkline(closes)}"
            "</div>"
        )

    st.markdown(
        '<div class="card"><div class="card-head"><h3>行情快照</h3>'
        f'{_tag("只读", "info", "auto")}</div>'
        f'<div class="quote-grid">{"".join(cards)}</div></div>',
        unsafe_allow_html=True,
    )


def _render_research(state: dict) -> None:
    research = state.get("research_summary") or {}
    if not research:
        return

    evidence = research.get("evidence") or []
    items: list[str] = []
    for item in evidence[:8]:
        confidence = item.get("confidence")
        conf_html = ""
        if confidence is not None:
            try:
                width = max(0.0, min(1.0, float(confidence))) * 100
                conf_html = (
                    f'<div class="conf"><i style="width:{width:.0f}%"></i></div>'
                    f'<span class="conf-num">{width:.0f}%</span>'
                )
            except (TypeError, ValueError):
                conf_html = ""
        items.append(
            '<div class="ev">'
            f'<div class="ev-top"><span class="src mono">{_esc(item.get("source"))}</span>'
            f"{conf_html}</div>"
            f'<p>{_esc(item.get("snippet"))}</p></div>'
        )

    insufficient = research.get("insufficient_evidence")
    tone = "warn" if insufficient else "ok"
    label = "证据不足" if insufficient else f"证据 {len(evidence)} 条"
    gaps = _data_gaps(state)
    gap_html = ""
    if gaps:
        gap_html = f'<div class="gap">数据缺口：{_esc("；".join(gaps))}</div>'

    st.markdown(
        '<div class="card"><div class="card-head"><h3>研究结论</h3>'
        f'{_tag(label, tone, "auto")}</div>'
        f'<p class="summary">{_esc(research.get("summary"))}</p>'
        f'<div class="ev-list">{"".join(items)}</div>{gap_html}</div>',
        unsafe_allow_html=True,
    )


def _render_proposal(state: dict) -> None:
    proposal = state.get("proposal") or {}
    if not proposal:
        return

    side = proposal.get("side")
    side_label = SIDE_LABELS.get(side, side or "--")
    side_tone = "up" if side == "buy" else "down"
    order_type = "限价" if proposal.get("order_type") == "limit" else "市价"
    limit_price = proposal.get("limit_price")
    status_label = STATUS_LABELS.get(proposal.get("status"), proposal.get("status") or "--")
    evidence_count = len(proposal.get("evidence") or [])
    notes = proposal.get("risk_notes") or []

    metrics = [
        _metric("标的", proposal.get("symbol") or "--"),
        _metric("方向", side_label, value_class=side_tone),
        _metric("数量", f"{proposal.get('quantity', '--')} 股"),
        _metric("订单类型", order_type, f"限价 {_num(limit_price)}" if limit_price else "按执行价"),
        _metric("证据", f"{evidence_count} 条"),
    ]
    notes_html = ""
    if notes:
        notes_html = (
            '<ul class="notes">'
            + "".join(f"<li>{_esc(note)}</li>" for note in notes)
            + "</ul>"
        )

    st.markdown(
        '<div class="card"><div class="card-head"><h3>交易提案</h3>'
        f'{_tag(status_label, "warn" if proposal.get("status") == "proposed" else "info", "auto")}'
        "</div>"
        f'<div class="metric-grid">{"".join(metrics)}</div>'
        f'<p class="summary" style="margin-top:12px">{_esc(proposal.get("reason"))}</p>'
        f"{notes_html}</div>",
        unsafe_allow_html=True,
    )


def _render_risk(state: dict) -> None:
    risk = state.get("risk_result") or {}
    if not risk:
        return

    passed = bool(risk.get("passed"))
    limits = risk.get("limits") or {}
    metrics = [
        _metric("请求数量", f"{risk.get('requested_quantity', '--')} 股"),
        _metric("可执行上限", f"{risk.get('adjusted_quantity', '--')} 股"),
        _metric("参考价", _num(risk.get("order_price"))),
        _metric("订单金额", _num(risk.get("order_notional"))),
        _metric(
            "单票仓位",
            _pct(risk.get("single_symbol_pct")),
            f"上限 {_pct(limits.get('max_single_symbol_pct'))}",
        ),
        _metric(
            "总仓位",
            _pct(risk.get("total_position_pct")),
            f"上限 {_pct(limits.get('max_total_position_pct'))}",
        ),
    ]
    violations = "".join(
        '<div class="violation">'
        f'<span class="code">{_esc(item.get("code"))}</span>'
        f'<p>{_esc(item.get("message"))}</p></div>'
        for item in risk.get("violations") or []
    )

    st.markdown(
        '<div class="card"><div class="card-head"><h3>硬风控</h3>'
        f'{_tag("通过" if passed else "拦截", "ok" if passed else "bad", "auto")}</div>'
        f'<div class="metric-grid">{"".join(metrics)}</div>{violations}</div>',
        unsafe_allow_html=True,
    )


def _render_execution(state: dict) -> None:
    execution = state.get("execution_result") or {}
    if not execution:
        return

    status = execution.get("status")
    tone = "ok" if status == "filled" else "bad"
    metrics = [
        _metric("订单号", execution.get("order_id") or "--"),
        _metric("成交数量", f"{execution.get('filled_qty', '--')} 股"),
        _metric("成交价", _num(execution.get("price"))),
        _metric("状态", status or "--", execution.get("reason") or ""),
    ]
    st.markdown(
        '<div class="card"><div class="card-head"><h3>模拟执行</h3>'
        f'{_tag("已成交" if status == "filled" else status or "--", tone, "auto")}</div>'
        f'<div class="metric-grid">{"".join(metrics)}</div></div>',
        unsafe_allow_html=True,
    )


def _render_result(state: dict) -> None:
    _render_quotes(state)
    _render_research(state)
    _render_proposal(state)
    _render_risk(state)
    _render_execution(state)


def _resume(message: dict, approved: bool) -> None:
    pending = message.get("pending") or {}
    token = pending.get("token")
    if not token:
        st.error("审批令牌缺失，无法提交决定。")
        return

    with st.spinner("提交人工审批决定…"):
        try:
            with trace_session(st.session_state.session_id):
                state = _get_graph().invoke(
                    Command(resume={"approved": approved, "token": token}),
                    config={"configurable": {"thread_id": message["run_id"]}},
                )
        except Exception as exc:
            st.error(f"审批提交失败：{type(exc).__name__}: {exc}")
            return

    message["state"] = _snapshot(state)
    message["pending"] = None
    message["content"] = _format_reply(state, None)
    st.rerun()


def _render_approval(message: dict) -> None:
    pending = message.get("pending") or {}
    if not pending:
        return

    proposal = pending.get("proposal") or {}
    risk = pending.get("risk_result") or {}
    token = pending.get("token") or ""
    masked = f"{token[:12]}…{token[-4:]}" if len(token) > 20 else token or "--"
    metrics = [
        _metric("标的", proposal.get("symbol") or "--"),
        _metric("方向", SIDE_LABELS.get(proposal.get("side"), proposal.get("side") or "--")),
        _metric("数量", f"{proposal.get('quantity', '--')} 股"),
        _metric("参考价", _num(risk.get("order_price"))),
    ]

    st.markdown(
        '<div class="card pending-card"><div class="card-head"><h3>人工审批 · 待决</h3>'
        f'{_tag("INTERRUPT", "warn", "auto")}</div>'
        '<p class="action-hint">提案已通过硬风控。批准后将写入模拟盘持仓，'
        "审批令牌只能使用一次；拒绝不会产生任何订单。</p>"
        f'<div class="metric-grid">{"".join(metrics)}</div>'
        f'<div class="token-line">approval_token · {_esc(masked)}</div></div>',
        unsafe_allow_html=True,
    )

    approve_col, reject_col, _ = st.columns([1.15, 1, 3.2])
    with approve_col:
        approve = st.button(
            "批准并模拟执行",
            type="primary",
            key=f"approve-{message['run_id']}",
            use_container_width=True,
        )
    with reject_col:
        reject = st.button(
            "拒绝提案",
            key=f"reject-{message['run_id']}",
            use_container_width=True,
        )
    if approve or reject:
        _resume(message, approved=bool(approve))


def _render_empty_state() -> None:
    st.markdown(
        '<div class="empty-intro"><span class="empty-kicker">READY TO RESEARCH</span>'
        "<h2>从一个问题开始</h2>"
        "<p>试试只读查询、标的研究，或直接生成一份需要人工审批的模拟盘提案。</p></div>",
        unsafe_allow_html=True,
    )
    examples = (
        ("01 · QUERY", "600519 最新价多少", "读取最新日线价格与模拟持仓"),
        ("02 · RESEARCH", "帮我研究 600519", "汇总行情、历史与文档证据"),
        ("03 · PROPOSE", "如果合适就买 100 股 600519", "生成提案并通过硬风控与人工审批"),
    )
    for column, (kicker, text, desc) in zip(st.columns(3), examples):
        with column:
            st.markdown(
                f'<div class="ex-card"><span>{_esc(kicker)}</span>'
                f"<strong>{_esc(text)}</strong><em>{_esc(desc)}</em></div>",
                unsafe_allow_html=True,
            )
            if st.button("使用这个示例", key=f"empty-{kicker}", use_container_width=True):
                st.session_state.queued_prompt = text
                st.rerun()


def _render_message(message: dict) -> None:
    role = message.get("role")
    with st.chat_message(role):
        if role == "user":
            st.markdown(message.get("content", ""))
            return
        st.markdown(
            f'<div class="reply">{_esc(message.get("content"))}</div>',
            unsafe_allow_html=True,
        )
        state = message.get("state") or {}
        _render_result(state)
        _render_approval(message)


# --------------------------------------------------------------------------- #
# 侧栏
# --------------------------------------------------------------------------- #
portfolio = _load_portfolio()
preferences = _load_preferences()

with st.sidebar:
    st.markdown(
        '<div class="brand-row"><span class="brand-dot"></span>'
        '<span class="brand">PAPER DESK</span></div>',
        unsafe_allow_html=True,
    )
    st.markdown(
        '<div class="side-note">模拟盘投研交易终端 · MVP</div>',
        unsafe_allow_html=True,
    )

    st.markdown('<div class="side-title">会话</div>', unsafe_allow_html=True)
    st.markdown(
        f'<div class="session-id mono">{_esc(st.session_state.session_id)}</div>',
        unsafe_allow_html=True,
    )
    if st.button("新建会话", use_container_width=True):
        st.session_state.session_id = f"ui-{uuid.uuid4().hex[:8]}"
        st.session_state.messages = []
        st.rerun()

    st.markdown('<div class="side-title">快捷指令</div>', unsafe_allow_html=True)
    for label, text in (
        ("查询行情", "600519 最新价多少"),
        ("研究标的", "帮我研究 600519"),
        ("生成提案", "如果合适就买 100 股 600519"),
        ("风控拦截", "全仓买入 1000 股 TSLA"),
    ):
        if st.button(label, key=f"quick-{label}", use_container_width=True):
            st.session_state.queued_prompt = text
            st.rerun()

    st.markdown('<div class="side-title">模拟持仓</div>', unsafe_allow_html=True)
    if portfolio:
        for position in portfolio:
            st.markdown(
                '<div class="pos-row">'
                f'<span class="sym">{_esc(position.get("symbol"))}</span>'
                f'<span class="meta">{_esc(position.get("qty"))} 股 · '
                f'成本 {_num(position.get("avg_cost"))}</span></div>',
                unsafe_allow_html=True,
            )
    else:
        st.caption("暂无模拟持仓")

    st.markdown('<div class="side-title">记忆偏好</div>', unsafe_allow_html=True)
    if preferences:
        for key, value in preferences.items():
            st.markdown(
                '<div class="pref-row">'
                f'<span class="key">{_esc(key)}</span>'
                f'<span class="val">{_esc(value)}</span></div>',
                unsafe_allow_html=True,
            )
    else:
        st.caption("暂无偏好；提案将使用默认值")

    with st.expander("编辑偏好"):
        with st.form("preference-form"):
            max_quantity = st.text_input(
                "max_quantity",
                value=preferences.get("max_quantity", ""),
                placeholder="例如 4",
            )
            preferred_symbols = st.text_input(
                "preferred_symbols",
                value=preferences.get("preferred_symbols", ""),
                placeholder="例如 600519,AAPL",
            )
            submitted = st.form_submit_button("保存偏好", use_container_width=True)
        if submitted:
            if max_quantity.strip() and not max_quantity.strip().isdigit():
                st.error("max_quantity 必须是正整数")
            else:
                try:
                    if max_quantity.strip():
                        invoke(
                            "write_memory",
                            {"key": "max_quantity", "text": max_quantity.strip()},
                        )
                    if preferred_symbols.strip():
                        invoke(
                            "write_memory",
                            {
                                "key": "preferred_symbols",
                                "text": preferred_symbols.strip(),
                            },
                        )
                    st.rerun()
                except Exception as exc:
                    st.error(f"保存失败：{type(exc).__name__}: {exc}")

    st.markdown('<div class="side-title">Trace</div>', unsafe_allow_html=True)
    traces = recent_traces(limit=200, session_id=st.session_state.session_id)
    st.caption(f"{len(traces)} 条事件 · 最新在前")
    for index, event in enumerate(reversed(traces)):
        title = f"{event['node']} · {event['duration_ms']:.2f} ms"
        if event.get("tool"):
            title += f" · {event['tool']}"
        with st.expander(title, expanded=index == 0 and bool(traces)):
            st.json(event)
    if st.button("清空当前 Trace", disabled=not traces, use_container_width=True):
        clear_traces(st.session_state.session_id)
        st.rerun()

    st.markdown(
        '<div class="footer-note">行情为 AkShare A 股日线，存在网络与空数据风险。'
        "所有订单均为模拟数据，不构成投资建议。</div>",
        unsafe_allow_html=True,
    )


# --------------------------------------------------------------------------- #
# 主区域
# --------------------------------------------------------------------------- #
latest_state: dict = {}
for message in reversed(st.session_state.messages):
    if message.get("role") == "assistant" and message.get("state"):
        latest_state = message["state"]
        break

latest_pending = bool(
    st.session_state.messages and st.session_state.messages[-1].get("pending")
)
latest_risk = latest_state.get("risk_result") or {}
latest_approval = latest_state.get("approval") or {}
risk_limits = latest_risk.get("limits") or {
    "max_single_symbol_pct": DEFAULT_LIMITS.max_single_symbol_pct,
    "max_total_position_pct": DEFAULT_LIMITS.max_total_position_pct,
}
settings = get_settings()

if latest_pending:
    risk_label, risk_tone = "待审批", "warn"
elif latest_risk:
    risk_label = "通过" if latest_risk.get("passed") else "拦截"
    risk_tone = "up" if latest_risk.get("passed") else "down"
else:
    risk_label, risk_tone = "--", "muted"

approval_label = (
    "待审批"
    if latest_pending
    else {"approved": "已批准", "rejected": "已拒绝"}.get(
        latest_approval.get("status"), "--"
    )
)
approval_tone = {
    "待审批": "warn",
    "已批准": "up",
    "已拒绝": "down",
}.get(approval_label, "muted")

st.markdown(
    """
<div class="hero">
  <div class="brand-row">
    <span class="brand-dot"></span>
    <span class="brand">TRADING AGENT · PAPER DESK</span>
    <span class="hero-tag">SIMULATION ONLY</span>
  </div>
  <h1>投研 · 提案 · 风控 · 审批</h1>
  <p>自然语言驱动的研究与模拟交易工作台。行情只读，执行必须经过代码强约束的风控与人工审批。</p>
  <div class="chips">
    <span class="chip"><strong>LangGraph</strong> 状态机</span>
    <span class="chip"><strong>SQLite</strong> 持仓与审批</span>
    <span class="chip"><strong>AkShare</strong> 日线行情</span>
    <span class="chip"><strong>Human-in-the-loop</strong> 一次性令牌</span>
  </div>
</div>
""",
    unsafe_allow_html=True,
)

st.markdown(
    '<div class="kpi-grid">'
    '<div class="kpi"><span>Intent</span>'
    f'<strong>{_esc(INTENT_LABELS.get(latest_state.get("intent"), latest_state.get("intent") or "--"))}</strong>'
    '<em>当前任务分支</em></div>'
    '<div class="kpi"><span>Risk Gate</span>'
    f'<strong class="{risk_tone}">{_esc(risk_label)}</strong>'
    f'<em>单票 {_pct(risk_limits.get("max_single_symbol_pct"))} · '
    f'总仓 {_pct(risk_limits.get("max_total_position_pct"))}</em></div>'
    '<div class="kpi"><span>Approval</span>'
    f'<strong class="{approval_tone}">{_esc(approval_label)}</strong>'
    '<em>人工审批节点</em></div>'
    '<div class="kpi"><span>Positions</span>'
    f'<strong>{len(portfolio)}</strong><em>模拟盘持仓标的</em></div>'
    '<div class="kpi"><span>Equity</span>'
    f'<strong>{_num(settings.paper_account_equity, 0)}</strong>'
    '<em>风控权益基线 · CNY</em></div>'
    "</div>",
    unsafe_allow_html=True,
)

if not st.session_state.messages:
    _render_empty_state()

for message in st.session_state.messages:
    _render_message(message)

queued_prompt = st.session_state.pop("queued_prompt", None)
typed_prompt = st.chat_input("输入：600519 最新价多少 / 帮我研究 600519 / 如果合适就买 100 股 600519")
prompt = queued_prompt or typed_prompt

if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    run_id = uuid.uuid4().hex
    with st.spinner("Agent 运行中 · 解析意图 → 调取证据 → 风控校验"):
        try:
            with trace_session(st.session_state.session_id):
                state = _get_graph().invoke(
                    {
                        "session_id": st.session_state.session_id,
                        "run_id": run_id,
                        "user_id": "default",
                        "user_input": prompt,
                    },
                    config={"configurable": {"thread_id": run_id}},
                )
        except Exception as exc:
            st.error(f"运行失败：{type(exc).__name__}: {exc}")
        else:
            st.session_state.messages.append(_assistant_message(state, run_id))
            st.rerun()
