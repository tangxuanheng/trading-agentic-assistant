from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from pydantic import BaseModel, Field

from ..config import get_settings
from ..graph.builder import build_graph
from ..services.rag_pipeline import ensure_backfill_started


@asynccontextmanager
async def lifespan(_: FastAPI):
    # 启动时后台回填历史资讯/研报，不阻塞服务就绪。
    ensure_backfill_started()
    yield


app = FastAPI(
    title="trading-agentic-assistant", version="0.1.0", lifespan=lifespan
)
_graph: Any = None


def get_graph() -> Any:
    global _graph
    if _graph is None:
        _graph = build_graph()
    return _graph


class RunRequest(BaseModel):
    user_input: str = Field(min_length=1)


class RunResponse(BaseModel):
    run_id: str
    state: dict[str, Any]


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "app": get_settings().app_name}


@app.post("/runs", response_model=RunResponse)
def run_agent(payload: RunRequest) -> RunResponse:
    run_id = uuid4().hex
    state = get_graph().invoke({"run_id": run_id, "user_input": payload.user_input})
    return RunResponse(run_id=run_id, state=state)
