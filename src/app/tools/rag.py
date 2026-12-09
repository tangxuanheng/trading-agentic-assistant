from ..models.tool_schemas import DocQuery, DocSearchResult
from ..services import rag as rag_service
from .registry import Permission, tool


@tool(
    name="search_docs",
    description="Search the research document index (read-only).",
    permission=Permission.READ,
    args_model=DocQuery,
    result_model=DocSearchResult,
)
def search_docs(args: DocQuery) -> DocSearchResult:
    return DocSearchResult(hits=rag_service.search(args.query, args.top_k))
