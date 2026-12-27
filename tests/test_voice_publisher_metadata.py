"""Offline publisher fixtures for dated, attributable article text."""

import json
from datetime import UTC, datetime

import pytest

from src.collectors import news_context
from src.collectors.figures import FigureBundle, FigureMention
from src.processors.speaker_attribution import attribution, source_date_error

TITLE = "Acme CEO warns export rules could slow expansion."
CLAIM = "Jane Smith warned export rules could slow expansion in overseas markets."
DATE = "2026-10-02T12:00:00Z"
OTHER_DATE = "2026-08-01T12:00:00Z"


def script(data):
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def article(**fields):
    return {"@type": "NewsArticle", "headline": TITLE, "datePublished": DATE, **fields}


def mirror(monkeypatch, html, title=TITLE):
    calls = []
    item = FigureMention(
        title + " - CNBC",
        f"<a>{title}</a> CNBC",
        datetime(2026, 10, 3, tzinfo=UTC),
        "https://news.google.com/rss/articles/example",
        "CNBC",
    )
    bundle = FigureBundle("Jane Smith", "query", items=[item])
    monkeypatch.setattr(news_context, "_resolve", lambda url: "https://www.cnbc.com/story")
    monkeypatch.setattr(news_context, "_fetch", lambda url: calls.append(url) or html.encode())
    return item, bundle, calls


def test_nested_graph_binds_the_literal_claim_and_date_without_fetching_embedded_links(monkeypatch):
    story = article(
        **{"@type": ["Thing", "https://schema.org/NewsArticle"]},
        headline={"@value": TITLE},
        datePublished=[{"@value": "2026-10-02T17:30:00+0530"}],
        dateModified="2026-10-03T00:00:00Z",
        url="https://outside.invalid/story",
        articleBody={"@value": f"<p>{CLAIM}</p><aside><p>Other story.</p></aside>"},
        image=article(datePublished=OTHER_DATE, articleBody="Unrelated."),
    )
    graph = [
        {"@graph": [article(headline="Other story", datePublished=OTHER_DATE)]},
        {"@graph": [{"@type": "WebPage", "mainEntity": [story]}]},
    ]
    html = '<script type="application/ld+json">{bad json</script>' + script(graph).replace(
        "application/ld+json", "Application/LD+JSON; charset=utf-8"
    )
    item, bundle, calls = mirror(monkeypatch, html)
    news_context.enrich_speaker_context([bundle], max_requests=1)
    assert calls == ["https://www.cnbc.com/story"]
    assert item.source_body == item.speaker_source_excerpt == CLAIM
    assert item.source_published_at == "2026-10-02T17:30:00+05:30"
    assert item.published_at == datetime(2026, 10, 3, tzinfo=UTC)
    assert item.speaker_context_diagnostic == "source_identity_bound"


def test_same_instant_across_metadata_and_offsets_is_not_a_conflict():
    html = (
        f"<h1>{TITLE}</h1>"
        '<meta name="article:published_time" content="2026-10-02T08:00:00-04:00">'
        '<time itemprop="datePublished" datetime="2026-10-03T01:00:00+13:00"></time>'
        + script(article())
        + script(article(datePublished="2026-10-02T12:00Z"))
    )
    date = news_context._published_at(html, TITLE, "")
    assert datetime.fromisoformat(date) == datetime.fromisoformat(DATE)


@pytest.mark.parametrize(
    "raw",
    [
        "2026-10-02",
        "2026-10-02T12:00:00",
        "2026-10-02T12:00:00+04:75",
        "2026-10-02T12:00:00+18:00",
        "2026-02-29T12:00:00Z",
        "0001-01-01T00:00:00+05:00",
    ],
)
def test_invalid_or_unspecified_offset_does_not_use_modified_time(raw):
    html = (
        f"<h1>{TITLE}</h1>"
        + script(article(datePublished=raw, dateModified=DATE))
        + f'<time itemprop="dateModified" datetime="{DATE}"></time>'
        + f'<meta property="article:modified_time" content="{DATE}">'
    )
    assert news_context._published_at(html, TITLE, "") == ""


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-09-25T23:59:00-01:00", ""),
        ("2026-09-26T00:10:00+01:00", "speaker_date_outside_window"),
        ("2026-10-03T23:59:00-01:00", "speaker_date_outside_window"),
    ],
)
def test_utc_calendar_boundary_is_unchanged(monkeypatch, raw, expected):
    html = script(article(datePublished=raw, dateModified=DATE, articleBody=CLAIM))
    item, bundle, _ = mirror(monkeypatch, html)
    news_context.enrich_speaker_context([bundle])
    assert source_date_error(item) == expected
    assert bool(getattr(item, "speaker_source_excerpt", "")) == (not expected)


def test_never_borrow_unrelated_dates_or_quote_text():
    html = (
        f"<h1>{TITLE}</h1>"
        + script(article(**{"@type": "ImageObject"}, articleBody=CLAIM))
        + script(article(headline="Other story", articleBody=CLAIM))
        + script(article(datePublished=None, description=CLAIM))
        + f'<aside><time itemprop="datePublished" datetime="{DATE}"></time></aside>'
        + f'<div itemscope itemtype="https://schema.org/VideoObject"><meta itemprop="datePublished" content="{DATE}"></div>'
        + f'<article><article><time itemprop="datePublished" datetime="{DATE}"></time><p>{CLAIM}</p></article></article>'
    )
    assert news_context._published_at(html, TITLE, "") == ""
    with pytest.raises(ValueError, match="article_body_empty"):
        news_context._body(html, TITLE, "")


def test_page_mismatch_wins_even_over_exact_structured_data():
    html = f'<h1>Other story</h1><meta property="og:title" content="{TITLE}">' + script(
        article(articleBody=CLAIM)
    )
    assert news_context._published_at(html, TITLE, "") == ""
    with pytest.raises(ValueError, match="article_title_mismatch"):
        news_context._body(html, TITLE, "")


def test_do_not_stitch_disagreeing_structured_bodies_or_unbound_page_text():
    html = (
        script([article(articleBody=CLAIM), article(articleBody="Smith denied the claim.")])
        + f"<article><p>{CLAIM}</p></article>"
    )
    assert news_context._published_at(html, TITLE, "")
    with pytest.raises(ValueError, match="article_body_missing"):
        news_context._body(html, TITLE, "")


def test_visible_blockquote_wins_over_structured_excerpt():
    html = (
        f"<h1>{TITLE}</h1><article><blockquote>{CLAIM}</blockquote><aside><p>Other.</p></aside></article>"
        + script(article(articleBody="Unrelated text."))
    )
    assert news_context._body(html, TITLE, "") == CLAIM


def test_plain_article_body_excludes_related_headings_and_dates():
    html = (
        f'<article><h1>{TITLE}</h1><time itemprop="datePublished" datetime="{DATE}"></time>'
        f'<div itemprop="articleBody">{CLAIM}'
        f'<article><h1>Related</h1><time itemprop="datePublished" datetime="{OTHER_DATE}"></time>'
        "<p>Different statement.</p></article></div></article>"
    )
    assert news_context._body(html, TITLE, "") == CLAIM
    assert news_context._published_at(html, TITLE, "") == "2026-10-02T12:00:00+00:00"


def test_oversized_text_is_not_cut_into_a_partial_claim():
    html = script(article(articleBody=CLAIM * 200))
    with pytest.raises(ValueError, match="article_body_missing"):
        news_context._body(html, TITLE, "")


@pytest.mark.parametrize("first", ["speaker", "technical"])
def test_date_conflict_cannot_be_overwritten_or_recast_as_recent_reporting(monkeypatch, first):
    title = "Jane Smith warns export rules could slow expansion."
    html = f'<h1>{title}</h1><meta property="article:published_time" content="{DATE}">' + script(
        article(headline=title, datePublished=OTHER_DATE, articleBody=CLAIM)
    )
    assert news_context._published_at(html, title, "") == ""
    item, bundle, calls = mirror(monkeypatch, html, title)
    monkeypatch.setattr(news_context, "needs_technical_context", lambda title: True)
    if first == "technical":
        news_context.enrich_technical_context([item])
        assert item.context_diagnostic == "source_date_conflict"
    news_context.enrich_speaker_context([bundle])
    news_context.enrich_technical_context([item])
    news_context.enrich_speaker_context([bundle])
    assert calls == ["https://www.cnbc.com/story"]
    assert item.speaker_context_diagnostic == "source_date_conflict"
    assert source_date_error(item) == "speaker_date_invalid"
    assert not getattr(item, "source_published_at", "")
    assert not getattr(item, "speaker_source_excerpt", "")
    assert not attribution(item, "Jane Smith", allow_recent_reporting=True)
