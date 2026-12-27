"""Only an independently reviewed empty selection can become editorial silence."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.collectors.company_news import CompanyNewsBundle, NewsItem
from src.config import COMPANY_HOLDINGS
from src.processors import news_summarizer
from src.processors.edition_review import EditionReview
from src.processors.editorial_history import EditorialHistory

WHEN = datetime(2026, 8, 11, tzinfo=UTC)


def bundle(ticker, *titles):
    holding = next(h for h in COMPANY_HOLDINGS if h.ticker == ticker)
    items = [
        NewsItem(title, WHEN, f"https://example.org/{ticker}/{i}", "Daily")
        for i, title in enumerate(titles)
    ]
    return CompanyNewsBundle(holding, items)


def articles():
    return [
        bundle("MSFT", "微软调整企业云服务的隐私权限。", "微软发布新的云计算芯片。"),
        bundle("AAPL", "苹果发布新一代手机芯片。"),
    ]


def replies(*values):
    responses = [
        value if isinstance(value, Exception) else SimpleNamespace(text=value, error=None)
        for value in values
    ]
    return SimpleNamespace(chat=Mock(side_effect=responses))


def rechecks(audit):
    return [row for row in audit if row["phase"] == "company_recheck"]


@pytest.mark.parametrize("quiet", ["0", "持仓无重要动态。"])
def test_recheck_is_scoped_to_each_company_and_uses_original_ids(quiet):
    news = articles()
    client = replies(quiet, "0", "3")
    result = news_summarizer.summarize(news, client=client)
    _, microsoft, apple = client.chat.call_args_list
    assert "#1 " in microsoft.args[0] and "#2 " in microsoft.args[0] and "#3 " not in microsoft.args[0]
    assert apple.args[0].startswith("#3 ") and "微软" not in apple.args[0]
    for call in (microsoft, apple):
        assert call.kwargs["task_only"] and not call.kwargs["thinking"]
        assert len(call.kwargs["task_extra"]) < 200 and call.kwargs["timeout"] <= 10
    assert [row["excerpt"] for row in result.evidence] == [news[1].items[0].title]
    assert EditionReview().accept("company", result)
    records = rechecks(result.selection_audit)
    assert [(r["ticker"], r["candidate_indexes"], r["indexes"]) for r in records] == [
        ("MSFT", [1, 2], []),
        ("AAPL", [3], [3]),
    ]


def test_confirmed_silence_archives_the_ballot_without_leaking_credentials():
    news = articles()
    news[1].items[0].url += "?token=sample-key"
    audit = []
    client = replies("0", "0", "0")
    result = news_summarizer.summarize(news, client=client, selection_audit=audit)
    assert result.is_silence and result.selection_audit is audit
    candidates = next(r["candidates"] for r in audit if r["phase"] == "candidate_window")
    assert [r["index"] for r in candidates] == [1, 2, 3]
    assert [r["title"] for r in candidates] == [item.title for b in news for item in b.items]
    assert "sample-key" not in str(audit)
    assert [r["status"] for r in audit if "status" in r] == ["silent", "silent", "silent"]


@pytest.mark.parametrize(
    "reply, status",
    [
        ("3", "invalid_reply"),  # a real ID, but from a different company
        ("1 2", "invalid_reply"),
        ("<strong>微软</strong>——未经证实的消息[1]", "invalid_reply"),
        (None, "unavailable"),
        (TimeoutError(), "unavailable"),
    ],
)
def test_failed_recheck_cannot_certify_silence(reply, status):
    audit = []
    client = replies("0", reply, "0")
    assert news_summarizer.summarize(articles(), client=client, selection_audit=audit) is None
    assert client.chat.call_count == 3
    assert [r["status"] for r in rechecks(audit)] == [status, "silent"]


def test_partial_failure_keeps_verified_evidence():
    client = replies("0", "1", TimeoutError())
    result = news_summarizer.summarize(articles(), client=client)
    assert [row["presentation_company"] for row in result.evidence] == ["MSFT"]
    assert rechecks(result.selection_audit)[1]["status"] == "unavailable"


def test_review_budget_bounds_calls_and_records_incomplete_review(monkeypatch):
    monkeypatch.setattr(news_summarizer, "_RECHECK_SECONDS", 0)
    client = replies("0")
    audit = []
    assert news_summarizer.summarize(articles(), client=client, selection_audit=audit) is None
    assert client.chat.call_count == 1
    assert [r["status"] for r in rechecks(audit)] == ["budget_exhausted"] * 2


def test_recheck_does_not_override_publication_history(tmp_path):
    history = EditorialHistory(tmp_path / "company.json", WHEN.date())
    news = articles()
    history.remember("company", "苹果", "苹果│" + news[1].items[0].title)
    result = news_summarizer.summarize(news, client=replies("0", "0", "3"), history=history)
    assert result.is_silence and not result.evidence
    assert rechecks(result.selection_audit)[1]["indexes"] == [3]
    assert result.selection_audit[-1] == {"phase": "history_filter", "status": "duplicate", "indexes": [3]}


def test_only_duplicate_survives_an_incomplete_recheck(tmp_path):
    history = EditorialHistory(tmp_path / "company.json", WHEN.date())
    news = articles()
    history.remember("company", "苹果", "苹果│" + news[1].items[0].title)
    client = replies("0", TimeoutError(), "3")
    assert news_summarizer.summarize(news, client=client, history=history) is None


def test_rechecked_story_needs_a_verified_translation_before_publication():
    news = [bundle("NVDA", "Nvidia announced a new enterprise chip.")]
    audit = []
    client = replies("0", "1", "▦ 1: 微软宣布关闭工厂。")
    assert news_summarizer.summarize(news, client=client, selection_audit=audit) is None
    assert client.chat.call_count == 3
    assert any(row["phase"] == "selected_translation" for row in audit)
    assert audit[-1]["status"] == "rejected"
