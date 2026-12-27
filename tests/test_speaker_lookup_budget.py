"""Source credits can prioritize a date lookup, never replace the date or identity."""

from datetime import UTC, datetime

import pytest

from src.collectors import news_context
from src.collectors.figures import FigureBundle, FigureMention
from src.processors.speaker_attribution import attribution

PUBLISHED = datetime(2026, 12, 22, 12, tzinfo=UTC)


def mirror(title, source, slug):
    return FigureMention(
        f"{title} - {source}",
        f"{title}  {source}",
        PUBLISHED,
        f"https://news.google.com/rss/articles/{slug}",
        source,
    )


def test_existing_domain_credit_gets_a_lookup_without_granting_undated_fallback(monkeypatch):
    title = "Jensen Huang says Nvidia prepared a new succession plan"
    item = mirror(title, "Bloomberg.com", "bloomberg")
    other = mirror("Jensen Huang says chip demand is rising", "CNBC", "cnbc")
    requested = []
    bundle = FigureBundle("黄仁勋", "query", "Jensen Huang", [other, item])
    assert news_context.requires_speaker_date(item)
    assert not attribution(item, "黄仁勋", allow_recent_reporting=True)

    def resolve(url):
        requested.append(url)
        return news_context._publisher_url("https://www.bloomberg.com/story")

    monkeypatch.setattr(news_context, "_resolve", resolve)
    monkeypatch.setattr(
        news_context,
        "_fetch",
        lambda url: (
            f'<h1>{title}</h1><meta property="article:published_time" content="2026-12-21T06:00:00Z">'
        ).encode(),
    )
    news_context.enrich_speaker_context([bundle], max_requests=1)
    assert requested == [item.url]
    assert item.source_published_at == "2026-12-21T06:00:00+00:00"
    assert attribution(item, "黄仁勋", excerpt=item.title)
    assert other.speaker_context_diagnostic == "source_date_unverified:request_limit"


def test_domain_credit_cannot_refresh_old_statement_or_use_modified_time(monkeypatch):
    title = "Jensen Huang says the company expanded manufacturing capacity"
    item = mirror(title, "Bloomberg.com", "old")
    monkeypatch.setattr(news_context, "_resolve", lambda url: "https://www.bloomberg.com/story")
    monkeypatch.setattr(
        news_context,
        "_fetch",
        lambda url: (
            f'<h1>{title}</h1><meta property="article:published_time" content="2026-11-01T06:00:00Z">'
            '<meta property="article:modified_time" content="2026-12-22T06:00:00Z">'
        ).encode(),
    )
    news_context.enrich_speaker_context([FigureBundle("黄仁勋", "", "Jensen Huang", [item])])
    assert item.source_published_at.startswith("2026-11-01")
    assert not attribution(item, "黄仁勋", allow_recent_reporting=True)


def test_disputed_full_name_is_not_a_missing_identity(monkeypatch):
    disputed = mirror(
        "If the market falls, Warren Buffett said this is the best move for investors",
        "Yahoo Finance",
        "disputed",
    )
    role = mirror("ASML CEO warns export controls could create rivals", "CNBC", "role")
    named = mirror("Satya Nadella says cloud demand is rising", "Reuters", "named")
    requested = []
    monkeypatch.setattr(news_context, "_resolve", lambda url: requested.append(url) or url)
    monkeypatch.setattr(news_context, "_fetch", lambda url: b"<h1>Unrelated article</h1>")
    news_context.enrich_speaker_context(
        [
            FigureBundle("巴菲特", "", "Warren Buffett", [disputed]),
            FigureBundle("纳德拉", "", "Satya Nadella", [named]),
            FigureBundle("Christophe Fouquet", "", "Christophe Fouquet", [role]),
        ],
        max_requests=2,
    )
    assert requested == [role.url, named.url]
    assert disputed.speaker_context_diagnostic == "source_date_unverified:request_limit"
    assert not attribution(disputed, "巴菲特", allow_recent_reporting=True)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.bloomberg.com.example.org/story",
        "http://www.bloomberg.com/story",
        "https://www.bloomberg.com:8080/story",
        "https://bloomberg.com/story",
    ],
)
def test_publisher_credit_cannot_authorize_a_direct_url_or_consume_a_slot(monkeypatch, url):
    bad = mirror("ASML CEO warns export controls could create rivals", "Bloomberg", "bad")
    bad.url = url
    good = mirror("Christophe Fouquet warns export controls could create rivals", "Reuters", "good")
    requested = []
    monkeypatch.setattr(news_context, "_resolve", lambda url: requested.append(url) or url)
    monkeypatch.setattr(news_context, "_fetch", lambda url: b"<h1>Unrelated article</h1>")
    news_context.enrich_speaker_context(
        [FigureBundle("Christophe Fouquet", "", "Christophe Fouquet", [bad, good])], max_requests=1
    )
    assert requested == [good.url]
    assert bad.speaker_context_diagnostic == "unsupported_publisher"
    assert not getattr(bad, "source_published_at", "")
