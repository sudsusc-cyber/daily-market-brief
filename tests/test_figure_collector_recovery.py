"""Offline checks for the bounded second source when Google returns no usable results."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from src.collectors import figure_official_sources, figures
from src.processors.figure_filter import candidate_window
from src.processors.news_selection import factual_excerpt
from src.processors.speaker_attribution import attribution
from src.utils import runtime_budget

NOW = datetime(2026, 12, 16, 22, 30, tzinfo=UTC)
CLAIM = "Tim Cook said that chip supply would constrain production next quarter."


def row(claim=CLAIM, **changes):
    return {
        "headline": "Apple quarterly production outlook",
        "summary": f"Apple reported results. {claim}",
        "datetime": int((NOW - timedelta(days=2)).timestamp()),
        "url": "https://www.reuters.com/technology/apple",
        "source": "Reuters",
        **changes,
    }


@pytest.fixture
def sources(monkeypatch, tmp_path):
    google, finnhub, official, requested = {}, {}, {}, []
    people = {en: (display, en, lang, en) for display, _, lang, en in figures.FIGURES}

    def primary(query, lang):
        result = google.get(query, [])
        if isinstance(result, Exception):
            raise result
        return result

    def secondary(client, ticker, start, end):
        requested.append(ticker)
        assert (start, end) == ("2026-12-09", "2026-12-16")
        result = finnhub.get(ticker, [])
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.delenv("BRIEF_LLM_CUTOFF_EPOCH", raising=False)
    monkeypatch.setattr(figures, "last_24h_window", lambda: (NOW - timedelta(days=1), NOW))
    monkeypatch.setattr(figures, "_fetch_google_news", primary)
    monkeypatch.setattr(figures, "_fetch_finnhub_company_news", secondary)
    monkeypatch.setattr(figure_official_sources, "fetch_all", lambda *_: official)
    path = tmp_path / "pushed.json"

    def collect(*names, key="test"):
        monkeypatch.setattr(figures, "FIGURES", [people[name] for name in names])
        return figures.fetch_all(path, finnhub_api_key=key)

    return SimpleNamespace(
        google=google,
        finnhub=finnhub,
        official=official,
        requested=requested,
        path=path,
        collect=collect,
    )


def test_filtered_google_recovers_exact_named_summary_without_advancing_history(sources):
    old, non_speech, duplicate = figures._finnhub_mentions_for_person(
        [
            row(datetime=int((NOW - timedelta(days=8)).timestamp())),
            row("Tim Cook at Apple."),
            row("Tim Cook said growth would slow."),
        ],
        person="蒂姆·库克",
        name_en="Tim Cook",
    )
    sources.google["Tim Cook"] = [old, non_speech, duplicate]
    prior = {figures._content_hash("蒂姆·库克", duplicate): (NOW - timedelta(days=1)).isoformat()}
    figures.commit_pushed(sources.path, prior)
    sources.finnhub["AAPL"] = [
        row("Tim Cook said growth would slow."),
        row(datetime=int(NOW.timestamp())),
        row(datetime=int((NOW - timedelta(days=8)).timestamp())),
        row("Tim Cook said in 2022 that product demand would grow."),
        row("James Cook said demand would grow. Tim Cook attended."),
        row("Tim Cook attended the event. The CEO said production would double."),
        row(url="https://unknown.example/voice", source="Unverified"),
        row(url="https://unknown.example/voice", source="Reuters"),
        row(url="https://finnhub.io/other?id=123", source="Reuters"),
        row(url="javascript:alert(1)"),
        row(),
    ]
    bundles, pending = sources.collect("Tim Cook")
    assert sources.requested == ["AAPL"]
    (item,) = bundles[0].items
    assert candidate_window(bundles[0]) == [item]
    assert item.snippet == row()["summary"] and item.title == row()["headline"]
    assert factual_excerpt(item) == CLAIM
    assert attribution(item, bundles[0].person, "Tim Cook", excerpt=CLAIM)["kind"] == "named_speech"
    assert pending == {**prior, figures._content_hash("蒂姆·库克", item): NOW.isoformat()}
    assert figures._load_pushed(sources.path) == prior


@pytest.mark.parametrize("google_error", [True, False])
def test_shared_ticker_reuses_cache_across_fallback_paths(sources, google_error):
    if google_error:
        sources.google["John Ternus"] = RuntimeError("Google unavailable")
    sources.finnhub["AAPL"] = [
        row("John Ternus said new factories will start production in March."),
        row(),
    ]
    bundles, _ = sources.collect("Tim Cook", "John Ternus")
    assert sources.requested == ["AAPL"]
    assert [len(b.items) for b in bundles] == [1, 1]
    assert all(b.error is None and b.person_en in b.items[0].snippet for b in bundles)


def test_nonempty_primary_official_and_unconfigured_people_do_not_trigger_requests(sources):
    item = figures.FigureMention(
        "Tim Cook says chip demand remains high.",
        "",
        NOW - timedelta(hours=2),
        "https://www.reuters.com/story",
        "Reuters",
    )
    sources.google["Tim Cook"] = [item]
    sources.official["纳德拉"] = [
        figures.FigureMention(
            "Satya Nadella says cloud demand increased.",
            "",
            item.published_at,
            "https://blogs.microsoft.com/story",
            "Microsoft Blog",
        )
    ]
    bundles, _ = sources.collect("Tim Cook", "Satya Nadella", "Howard Marks")
    assert [len(b.items) for b in bundles] == [1, 1, 0]
    sources.collect("Jensen Huang", key="")
    assert not sources.requested


def test_optional_failure_is_not_retried_and_request_cap_does_not_displace_error_fallback(sources):
    sources.google["Jensen Huang"] = RuntimeError("Google unavailable")
    sources.finnhub["AAPL"] = RuntimeError("Finnhub unavailable")
    bundles, pending = sources.collect(
        "Tim Cook", "John Ternus", "Lisa Su", "Ron Vachris", "Jamie Dimon", "Jensen Huang"
    )
    assert sources.requested == ["NVDA", "AAPL", "AMD", "COST"]
    assert not pending and all(not b.items and b.error is None for b in bundles)


def test_skips_optional_requests_near_collector_deadline(sources, monkeypatch):
    clock = iter([0.0, 89.0])
    monkeypatch.setattr(figures, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    bundles, pending = sources.collect("Tim Cook")
    assert not sources.requested and not pending and not bundles[0].items


def test_optional_timeout_keeps_completed_sources(sources, monkeypatch):
    monkeypatch.setattr(runtime_budget, "_TIMEOUT_EVENTS", [])
    sources.finnhub["AAPL"] = [row()]
    sources.finnhub["AMD"] = runtime_budget.StageTimeout("supplement_empty")
    bundles, pending = sources.collect("Tim Cook", "Lisa Su", "Ron Vachris")
    assert sources.requested == ["AAPL", "AMD"]
    assert [len(b.items) for b in bundles] == [1, 0, 0]
    assert list(pending) == [figures._content_hash("蒂姆·库克", bundles[0].items[0])]


def test_corporate_headline_cannot_replace_named_statement_in_same_summary(sources):
    headline = "Apple announces an updated production schedule"
    sources.finnhub["AAPL"] = [
        row(headline=headline),
        row("Apple said demand would fall. Tim Cook visited the factory.", headline=headline),
    ]
    bundles, _ = sources.collect("Tim Cook")
    (item,) = bundles[0].items
    assert item.title == headline
    assert factual_excerpt(item) == CLAIM
    assert candidate_window(bundles[0]) == [item]


def test_syndicated_supplement_needs_known_credit_and_article_link(sources):
    url = "https://finnhub.io/api/news?id=123"
    sources.finnhub["AAPL"] = [
        row(url=url, source="Unverified"), row(url=url, source="Reuters")
    ]
    bundles, _ = sources.collect("Tim Cook")
    (item,) = bundles[0].items
    assert item.url == url and item.source == "Reuters" and factual_excerpt(item) == CLAIM
