import uuid

import streamlit as st

from src.app.config import get_settings
from src.app.graph.builder import build_graph
from src.app.observability.trace import clear_traces, recent_traces, trace_session
from src.app.persistence.checkpointer import get_checkpointer
from src.app.services.db import init_db

st.set_page_config(page_title="Trading Agent", layout="centered")
st.title("模拟盘投研交易 Agent")
st.caption("仅用于模拟盘研究、提案、风控和人工审批流程演示。")


@st.cache_resource
def _get_graph():
    settings = get_settings()
    init_db(settings.db_path).close()
    return build_graph(checkpointer=get_checkpointer(settings.db_path))


def _format_reply(state: dict) -> str:
    interrupts = state.get("__interrupt__") or []
    if interrupts:
        proposal = (interrupts[0].value.get("proposal") or {})
        return (
            "提案已通过风控并停在人工审批节点："
            f"{proposal.get('symbol')} {proposal.get('side')} "
            f"{proposal.get('quantity')} 股。当前页面不执行未审批订单。"
        )
    risk_result = state.get("risk_result") or {}
    if risk_result and not risk_result.get("passed"):
        reasons = "；".join(
            item["message"] for item in risk_result.get("violations", [])
        )
        return f"提案已被风控拦截：{reasons or '未通过风险检查'}"
    if state.get("execution_result"):
        return f"模拟执行结果：{state['execution_result']}"
    if state.get("proposal"):
        proposal = state["proposal"]
        return f"已生成模拟盘提案：{proposal['symbol']} {proposal['side']} {proposal['quantity']} 股。"
    if state.get("research_summary"):
        return state["research_summary"]["summary"]
    quotes = [
        item["data"]["price"]
        for item in state.get("evidence") or []
        if item.get("tool") == "get_quote"
        and (item.get("data") or {}).get("price") is not None
    ]
    if quotes:
        return f"最新可得日收盘价：{quotes[0]}。数据仅用于模拟演示。"
    return f"查询完成，返回 {len(state.get('evidence') or [])} 条结果。"


if "session_id" not in st.session_state:
    st.session_state.session_id = f"ui-{uuid.uuid4().hex[:8]}"
if "messages" not in st.session_state:
    st.session_state.messages = []

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

prompt = st.chat_input("输入你的投研问题或模拟交易意图")
if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    run_id = uuid.uuid4().hex
    with st.spinner("Agent 运行中"), trace_session(st.session_state.session_id):
        state = _get_graph().invoke(
            {
                "session_id": st.session_state.session_id,
                "run_id": run_id,
                "user_id": "default",
                "user_input": prompt,
            },
            config={"configurable": {"thread_id": run_id}},
        )
    reply = _format_reply(state)
    st.session_state.messages.append({"role": "assistant", "content": reply})
    with st.chat_message("assistant"):
        st.markdown(reply)

st.sidebar.header("当前 Session")
st.sidebar.code(st.session_state.session_id)
traces = recent_traces(limit=100, session_id=st.session_state.session_id)
st.sidebar.caption(f"Trace 事件：{len(traces)} 条（最新在前）")
for index, event in enumerate(reversed(traces)):
    title = f"{event['node']} · {event['duration_ms']:.2f} ms"
    if event.get("tool"):
        title += f" · {event['tool']}"
    with st.sidebar.expander(title, expanded=index == 0 and bool(traces)):
        st.json(event)
if st.sidebar.button("清空当前 Trace", disabled=not traces):
    clear_traces(st.session_state.session_id)
    st.rerun()
