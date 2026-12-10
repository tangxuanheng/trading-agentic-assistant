import json
import re
from typing import Any

from openai import OpenAI

from ..config import Settings, get_settings
from ..models.state_models import Evidence, Intent, IntentClassification

_KEYWORD_RULES: dict[Intent, list[str]] = {
    Intent.PROPOSE: [
        "买入", "卖出", "建仓", "加仓", "减仓", "下单", "买", "卖",
        "buy", "sell", "trade", "order", "交易",
    ],
    Intent.RESEARCH: [
        "研究", "分析", "调研", "基本面", "为什么", "走势",
        "research", "analyze", "analysis",
    ],
    Intent.REVIEW: [
        "复盘", "回顾", "表现", "收益", "review", "performance",
    ],
    Intent.QUERY: [
        "价格", "行情", "最新价", "现价", "持仓", "盈亏", "余额",
        "新闻", "资讯", "消息", "研报", "评级", "目标价",
        "quote", "price", "portfolio", "position", "holdings", "news", "report",
    ],
}


def _extract_json(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text


class LLMClient:
    """OpenAI-compatible client with a deterministic keyword fallback."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: OpenAI | None = None
        if settings.llm_api_key:
            self._client = OpenAI(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url or None,
            )

    @property
    def available(self) -> bool:
        return self._client is not None

    def classify_intent(self, user_input: str) -> IntentClassification:
        if self._client is not None:
            try:
                return self._classify_with_llm(user_input)
            except Exception:
                # Fall through to keyword fallback on any LLM failure.
                pass
        return self._classify_by_keywords(user_input)

    def summarize_research(self, user_input: str, evidence: list[Evidence]) -> str:
        if self._client is None:
            return ""
        evidence_payload = [item.model_dump(mode="json") for item in evidence]
        prompt = (
            "你是投研摘要生成器。只能使用给定证据中的事实，不得补充任何外部信息，"
            "也不得编造结论。用简洁中文回答用户问题，只输出 JSON："
            '{"summary":"摘要"}。\n'
            f"用户问题: {user_input}\n"
            f"证据: {json.dumps(evidence_payload, ensure_ascii=False)}"
        )
        try:
            response = self._client.chat.completions.create(
                model=self.settings.llm_model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0,
                response_format={"type": "json_object"},
                timeout=20,
            )
            content = response.choices[0].message.content or ""
            payload = json.loads(_extract_json(content))
            summary = payload.get("summary")
            return summary.strip() if isinstance(summary, str) else ""
        except Exception:
            return ""

    def _classify_with_llm(self, user_input: str) -> IntentClassification:
        schema = IntentClassification.model_json_schema()
        prompt = (
            "你是模拟盘投研交易 Agent 的意图分类器。"
            "将用户输入分类为 query / research / propose / review 之一，"
            "并给出一句简短理由。只输出符合下方 JSON Schema 的 JSON，不要输出其他文字。\n"
            f"JSON Schema: {json.dumps(schema, ensure_ascii=False)}\n"
            f"用户输入: {user_input}"
        )
        response = self._client.chat.completions.create(  # type: ignore[union-attr]
            model=self.settings.llm_model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            response_format={"type": "json_object"},
            timeout=15,
        )
        content = response.choices[0].message.content or ""
        return IntentClassification.model_validate_json(_extract_json(content))

    def _classify_by_keywords(self, user_input: str) -> IntentClassification:
        text = user_input.lower()
        for intent, keywords in _KEYWORD_RULES.items():
            if any(keyword.lower() in text for keyword in keywords):
                return IntentClassification(
                    intent=intent,
                    reasoning=f"keyword fallback: matched [{intent.value}]",
                )
        return IntentClassification(
            intent=Intent.QUERY,
            reasoning="keyword fallback: default query",
        )


def get_llm_client() -> LLMClient:
    return LLMClient(settings=get_settings())
