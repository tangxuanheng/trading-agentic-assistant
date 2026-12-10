"""Offline tests for news, reports, instruments and calendar providers."""

import json
import sys
import types
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import pandas as pd
import pytest

from src.app.data.providers import (
    AkShareCalendarProvider,
    AkShareInstrumentProvider,
    AkShareNewsProvider,
    AkShareProvider,
    AkShareReportProvider,
    BaostockProvider,
    EastmoneyProvider,
    ProviderError,
    SinaProvider,
    TencentInstrumentProvider,
    TencentProvider,
)
from src.app.data.symbols import parse_symbol

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _ok_client() -> httpx.Client:
    return httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200))
    )


class StubEastmoney(EastmoneyProvider):
    def __init__(self, *, text: str = "", payload=None) -> None:
        super().__init__(client=_ok_client())
        self.text = text
        self.payload = payload
        self.last_url = None
        self.last_params = None

    def _get_text(self, url, params=None, headers=None, encoding=None):
        self.last_url, self.last_params = url, params
        return self.text

    def _get_json(self, url, params=None, headers=None, encoding=None):
        self.last_url, self.last_params = url, params
        return self.payload


class StubTencentInstruments(TencentInstrumentProvider):
    def __init__(self, text: str) -> None:
        super().__init__(client=_ok_client())
        self.text = text
        self.last_url = None

    def _get_text(self, url, params=None, headers=None, encoding=None):
        self.last_url = url
        return self.text


NEWS_PAYLOAD = {
    "result": {
        "cmsArticleWebOld": [
            {
                "date": "2026-12-10 09:30:00",
                "code": "202612100001",
                "title": "<em>贵州茅台</em>获机构增持",
                "content": "<p>机构认为<em>贵州茅台</em>基本面稳健。</p>",
                "mediaName": "证券时报",
                "url": "https://finance.eastmoney.com/a/202612100001.html",
            },
            {
                "date": "2026-12-01 08:00:00",
                "code": "202612010002",
                "title": "<em>白酒</em>板块回调",
                "content": "<em>白酒</em>板块走弱",
                "mediaName": "东方财富",
                "url": "https://finance.eastmoney.com/a/202612010002.html",
            },
        ]
    }
}

REPORTS_PAYLOAD = {
    "data": [
        {
            "title": "贵州茅台三季报点评",
            "stockCode": "600519",
            "orgName": "中信证券股份有限公司",
            "orgSName": "中信证券",
            "publishDate": "2026-11-20 00:00:00.000",
            "infoCode": "AP202611201234",
            "emRatingName": "买入",
            "predictThisYearEps": "71.20",
            "predictThisYearPe": "21.4",
        },
        {
            "title": "贵州茅台跟踪报告",
            "stockCode": "600519",
            "orgName": "华泰证券股份有限公司",
            "orgSName": "",
            "publishDate": "2026-10-15 00:00:00.000",
            "infoCode": "AP202610151234",
            "emRatingName": "增持",
            "predictThisYearEps": "70.00",
            "predictThisYearPe": "22.0",
        },
        {
            "title": "其他公司研报",
            "stockCode": "000001",
            "orgName": "示例证券",
            "orgSName": "示例证券",
            "publishDate": "2026-11-01 00:00:00.000",
            "infoCode": "AP202611010001",
            "emRatingName": "中性",
            "predictThisYearEps": "1.00",
            "predictThisYearPe": "10.0",
        },
    ]
}

SMARTBOX_BODY = (
    "sh~600519~\\u8d35\\u5dde\\u8305\\u53f0~gzmt~GP-A"
    "^sz~000001~\\u5e73\\u5b89\\u94f6\\u884c~payh~GP-A"
    "^sh~000001~\\u4e0a\\u8bc1\\u6307\\u6570~szzs~ZS"
    "^hk~00700~\\u817e\\u8baf\\u63a7\\u80a1~txkg~GP-A"
)


def _jsonp(payload) -> str:
    return "cb(" + json.dumps(payload, ensure_ascii=False) + ");"


def test_eastmoney_news_parses_jsonp_and_filters_since() -> None:
    provider = StubEastmoney(text=_jsonp(NEWS_PAYLOAD))

    items = provider.search_news(
        parse_symbol("600519"), None, limit=10, since=date(2026, 12, 5)
    )

    assert provider.last_url == "https://search-api-web.eastmoney.com/search/jsonp"
    assert provider.last_params["cb"] == "cb"
    param = json.loads(provider.last_params["param"])
    assert param["keyword"] == "600519"
    assert param["type"] == ["cmsArticleWebOld"]
    assert param["param"]["cmsArticleWebOld"]["pageSize"] == 10

    assert len(items) == 1
    item = items[0]
    assert item.id == "em-news-202612100001"
    assert item.symbol == "600519.SH"
    assert item.title == "贵州茅台获机构增持"
    assert item.summary == "机构认为贵州茅台基本面稳健。"
    assert item.url == "https://finance.eastmoney.com/a/202612100001.html"
    assert item.source == "证券时报"
    assert item.published_at == datetime(2026, 12, 10, 9, 30, tzinfo=SHANGHAI)
    assert item.source_priority == 90


def test_eastmoney_news_query_override_and_empty() -> None:
    provider = StubEastmoney(text=_jsonp(NEWS_PAYLOAD))

    items = provider.search_news(None, "白酒", limit=1)

    param = json.loads(provider.last_params["param"])
    assert param["keyword"] == "白酒"
    assert provider.last_params["cb"] == "cb"
    assert len(items) == 1
    assert items[0].symbol is None
    assert items[0].published_at == datetime(2026, 12, 10, 9, 30, tzinfo=SHANGHAI)

    empty = StubEastmoney(text=_jsonp({"result": {"cmsArticleWebOld": []}}))
    with pytest.raises(ProviderError) as excinfo:
        empty.search_news(parse_symbol("600519"), None)
    assert excinfo.value.code == "no_data"

    with pytest.raises(ProviderError) as excinfo:
        StubEastmoney(text="not-jsonp").search_news(parse_symbol("600519"), None)
    assert excinfo.value.code == "data_error"


def test_eastmoney_reports_parse_fields_and_sort() -> None:
    provider = StubEastmoney(payload=REPORTS_PAYLOAD)
    today = datetime.now(SHANGHAI).date().isoformat()

    reports = provider.get_reports(parse_symbol("600519"), limit=10)

    assert provider.last_url == "https://reportapi.eastmoney.com/report/list"
    assert provider.last_params["code"] == "600519"
    assert provider.last_params["pageSize"] == 10
    assert provider.last_params["beginTime"] == "2000-01-01"
    assert provider.last_params["endTime"] == today

    # Rows for other stock codes are filtered out.
    assert [report.id for report in reports] == [
        "em-report-AP202611201234",
        "em-report-AP202610151234",
    ]
    first, second = reports
    assert first.symbol == "600519.SH"
    assert first.title == "贵州茅台三季报点评"
    assert first.org == "中信证券"
    assert first.rating == "买入"
    assert first.publish_date == date(2026, 11, 20)
    assert first.eps_forecast == "71.20"
    assert first.pe_forecast == "21.4"
    assert (
        first.url
        == "https://data.eastmoney.com/report/info/AP202611201234.html"
    )
    assert first.source == "eastmoney"
    assert first.source_priority == 90
    # Empty orgSName falls back to orgName.
    assert second.org == "华泰证券股份有限公司"


def test_eastmoney_reports_since_filter_and_empty() -> None:
    provider = StubEastmoney(payload=REPORTS_PAYLOAD)

    reports = provider.get_reports(
        parse_symbol("600519"), limit=10, since=date(2026, 11, 1)
    )

    assert provider.last_params["beginTime"] == "2026-11-01"
    assert [report.id for report in reports] == ["em-report-AP202611201234"]

    with pytest.raises(ProviderError) as excinfo:
        StubEastmoney(payload={"data": None}).get_reports(parse_symbol("600519"))
    assert excinfo.value.code == "no_data"


def test_tencent_smartbox_decodes_unicode_and_filters_types() -> None:
    provider = StubTencentInstruments(text='v_hint="' + SMARTBOX_BODY + '";')

    items = provider.search_instruments("茅台", limit=10)

    assert provider.last_url.startswith("https://smartbox.gtimg.cn/s3/?v=2&q=")
    assert "t=all" in provider.last_url
    assert [item.symbol for item in items] == ["600519.SH", "000001.SZ"]
    assert items[0].name == "贵州茅台"
    assert items[1].name == "平安银行"
    assert items[0].exchange == "SH"
    assert items[0].board is None
    assert items[0].status is None
    assert items[0].source == "tencent"
    assert items[0].source_priority == 80

    assert len(provider.search_instruments("茅台", limit=1)) == 1


def test_tencent_smartbox_invalid_and_empty() -> None:
    with pytest.raises(ProviderError) as excinfo:
        StubTencentInstruments(text="garbage").search_instruments("茅台")
    assert excinfo.value.code == "data_error"

    with pytest.raises(ProviderError) as excinfo:
        StubTencentInstruments(text='v_hint="";').search_instruments("茅台")
    assert excinfo.value.code == "no_data"

    index_only = "sh~000001~\\u4e0a\\u8bc1\\u6307\\u6570~szzs~ZS"
    with pytest.raises(ProviderError) as excinfo:
        StubTencentInstruments(
            text='v_hint="' + index_only + '";'
        ).search_instruments("上证")
    assert excinfo.value.code == "no_data"


def _install_fake_akshare(monkeypatch, **functions) -> None:
    monkeypatch.setitem(sys.modules, "akshare", types.SimpleNamespace(**functions))


def test_akshare_instruments_list_and_search(monkeypatch) -> None:
    frame = pd.DataFrame(
        [
            {"code": "600519", "name": "贵州茅台"},
            {"code": "000001", "name": "平安银行"},
            {"code": "bad", "name": "非法代码"},
        ]
    )
    _install_fake_akshare(monkeypatch, stock_info_a_code_name=lambda: frame)

    provider = AkShareInstrumentProvider()
    items = provider.list_instruments()

    assert [item.symbol for item in items] == ["600519.SH", "000001.SZ"]
    assert items[0].name == "贵州茅台"
    assert items[0].exchange == "SH"
    assert items[0].source == "akshare"
    assert items[0].source_priority == 60
    assert provider.list_instruments(limit=1)[0].code == "600519"
    assert provider.search_instruments("茅台")[0].symbol == "600519.SH"
    assert provider.search_instruments("000001")[0].name == "平安银行"

    with pytest.raises(ProviderError) as excinfo:
        provider.search_instruments("不存在")
    assert excinfo.value.code == "no_data"


def test_akshare_instruments_error_mapping(monkeypatch) -> None:
    _install_fake_akshare(monkeypatch)
    with pytest.raises(ProviderError) as excinfo:
        AkShareInstrumentProvider().list_instruments()
    assert excinfo.value.code == "provider_unavailable"

    def boom():
        raise RuntimeError("network down")

    _install_fake_akshare(monkeypatch, stock_info_a_code_name=boom)
    with pytest.raises(ProviderError) as excinfo:
        AkShareInstrumentProvider().list_instruments()
    assert excinfo.value.code == "network_error"


def test_akshare_calendar_fills_every_day(monkeypatch) -> None:
    frame = pd.DataFrame(
        {
            "trade_date": [
                date(2026, 12, 9),
                date(2026, 12, 10),
                date(2026, 12, 14),
            ]
        }
    )
    _install_fake_akshare(monkeypatch, calendar_trade_date_hist_sina=lambda: frame)

    days = AkShareCalendarProvider().get_trade_days(
        date(2026, 12, 8), date(2026, 12, 13)
    )

    assert [day.trade_date for day in days] == [
        date(2026, 12, 8),
        date(2026, 12, 9),
        date(2026, 12, 10),
        date(2026, 12, 11),
        date(2026, 12, 12),
        date(2026, 12, 13),
    ]
    assert {day.trade_date for day in days if day.is_open} == {
        date(2026, 12, 9),
        date(2026, 12, 10),
    }
    assert all(day.source == "akshare" for day in days)


def test_akshare_calendar_legacy_function_and_errors(monkeypatch) -> None:
    frame = pd.DataFrame({"trade_date": [date(2026, 12, 10)]})
    _install_fake_akshare(monkeypatch, tool_trade_date_hist_sina=lambda: frame)

    days = AkShareCalendarProvider().get_trade_days(
        date(2026, 12, 10), date(2026, 12, 10)
    )
    assert len(days) == 1
    assert days[0].is_open is True

    _install_fake_akshare(monkeypatch)
    with pytest.raises(ProviderError) as excinfo:
        AkShareCalendarProvider().get_trade_days()
    assert excinfo.value.code == "provider_unavailable"

    def boom():
        raise RuntimeError("network down")

    _install_fake_akshare(monkeypatch, calendar_trade_date_hist_sina=boom)
    with pytest.raises(ProviderError) as excinfo:
        AkShareCalendarProvider().get_trade_days(date(2026, 12, 1), date(2026, 12, 2))
    assert excinfo.value.code == "network_error"


def test_akshare_news_column_mapping_and_truncation(monkeypatch) -> None:
    long_body = "<p>" + "甲" * 2500 + "</p>"
    frame = pd.DataFrame(
        [
            {
                "新闻标题": "贵州茅台发布公告",
                "新闻内容": long_body,
                "发布时间": "2026-12-10 08:30:00",
                "文章来源": "东方财富",
                "新闻链接": "https://finance.eastmoney.com/a/1.html",
            },
            {
                "标题": "白酒行业周报",
                "内容": "行业动态",
                "时间": "2026-12-01 07:00:00",
                "来源": "新浪财经",
            },
        ]
    )
    _install_fake_akshare(monkeypatch, stock_news_em=lambda **kwargs: frame)

    items = AkShareNewsProvider().search_news(parse_symbol("600519"), None, limit=10)

    assert [item.title for item in items] == ["贵州茅台发布公告", "白酒行业周报"]
    assert items[0].id == "https://finance.eastmoney.com/a/1.html"
    assert items[0].symbol == "600519.SH"
    assert items[0].source == "东方财富"
    assert items[0].published_at == datetime(2026, 12, 10, 8, 30, tzinfo=SHANGHAI)
    assert items[0].summary is not None
    assert len(items[0].summary) == 2000
    assert items[1].source == "新浪财经"
    assert items[1].id.startswith("ak-news-")
    assert items[0].source_priority == 60

    filtered = AkShareNewsProvider().search_news(
        parse_symbol("600519"), None, since=date(2026, 12, 5)
    )
    assert [item.title for item in filtered] == ["贵州茅台发布公告"]


def test_akshare_news_missing_api_and_errors(monkeypatch) -> None:
    _install_fake_akshare(monkeypatch)
    with pytest.raises(ProviderError) as excinfo:
        AkShareNewsProvider().search_news(parse_symbol("600519"), None)
    assert excinfo.value.code == "provider_unavailable"

    def boom(**kwargs):
        raise RuntimeError("network down")

    _install_fake_akshare(monkeypatch, stock_news_em=boom)
    with pytest.raises(ProviderError) as excinfo:
        AkShareNewsProvider().search_news(parse_symbol("600519"), None)
    assert excinfo.value.code == "network_error"


def test_akshare_reports_mapping_and_sort(monkeypatch) -> None:
    frame = pd.DataFrame(
        [
            {
                "股票代码": "600519",
                "报告名称": "贵州茅台三季报点评",
                "东财评级": "买入",
                "机构": "中信证券",
                "日期": "2026-12-09",
                "2026-盈利预测-收益": "71.2",
                "2026-盈利预测-市盈率": "20.5",
            },
            {
                "股票代码": "600519",
                "报告名称": "贵州茅台跟踪报告",
                "东财评级": "增持",
                "机构": "华泰证券",
                "日期": "2026-11-01",
                "2026-盈利预测-收益": "70.0",
                "2026-盈利预测-市盈率": "21.0",
            },
        ]
    )
    _install_fake_akshare(monkeypatch, stock_research_report_em=lambda **kwargs: frame)

    reports = AkShareReportProvider().get_reports(parse_symbol("600519"), limit=10)

    assert [report.title for report in reports] == [
        "贵州茅台三季报点评",
        "贵州茅台跟踪报告",
    ]
    first = reports[0]
    assert first.symbol == "600519.SH"
    assert first.org == "中信证券"
    assert first.rating == "买入"
    assert first.publish_date == date(2026, 12, 9)
    assert first.eps_forecast == "71.2"
    assert first.pe_forecast == "20.5"
    assert first.id.startswith("ak-report-")
    assert first.source == "akshare"
    assert first.source_priority == 60

    filtered = AkShareReportProvider().get_reports(
        parse_symbol("600519"), since=date(2026, 12, 1)
    )
    assert [report.title for report in filtered] == ["贵州茅台三季报点评"]


def test_akshare_reports_missing_api_and_errors(monkeypatch) -> None:
    _install_fake_akshare(monkeypatch)
    with pytest.raises(ProviderError) as excinfo:
        AkShareReportProvider().get_reports(parse_symbol("600519"))
    assert excinfo.value.code == "provider_unavailable"

    def boom(**kwargs):
        raise RuntimeError("network down")

    _install_fake_akshare(monkeypatch, stock_research_report_em=boom)
    with pytest.raises(ProviderError) as excinfo:
        AkShareReportProvider().get_reports(parse_symbol("600519"))
    assert excinfo.value.code == "network_error"


def test_provider_priority_ordering() -> None:
    assert TencentProvider.priority == 80
    assert SinaProvider.priority == 70
    assert EastmoneyProvider.priority == 90
    assert AkShareProvider.priority == 60
    assert BaostockProvider.priority == 50
    assert TencentInstrumentProvider.priority == 80
    assert AkShareInstrumentProvider.priority == 60
    assert AkShareNewsProvider.priority == 60
    assert AkShareReportProvider.priority == 60
    assert AkShareCalendarProvider.priority == 60
