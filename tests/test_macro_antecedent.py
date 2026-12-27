"""A lead attributing an attack must keep the event it refers to."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from src.collectors.company_news import NewsItem
from src.collectors.macro_news import MacroNewsItem
from src.processors.news_selection import (
    factual_excerpt,
    macro_geography_context,
    publishable_excerpt,
)
from src.processors.source_grounding import checked_excerpt, grounded_text, source_sentences
from src.processors.thesis.extractor import _verified_grounding_row

TITLE = "Four Iranians killed in drone strike in Iraq"
LEAD = "Tehran blames the US for the attack as tensions escalate across the Middle East"


def report(title=TITLE, summary=LEAD):
    return MacroNewsItem(
        title,
        datetime(2026, 12, 22, tzinfo=UTC),
        "https://example.org/story",
        "Example",
        summary=summary,
    )


@pytest.mark.parametrize(
    ("title", "summary"),
    [
        (TITLE, LEAD),
        ("Missile strike damages coastal refinery", "Officials blamed rebels for the attack."),
        ("Two sailors hurt in attack on a tanker", "No group has claimed responsibility."),
        ("Air raid hits a power station", "Local fighters denied responsibility for the raid."),
        (
            "Airstrike damages port facilities",
            "Officials condemned the attack, saying talks must resume.",
        ),
        ("无人机袭击导致一座炼油厂停产", "当地武装组织宣布对此负责。"),
    ],
)
def test_bare_incident_attribution_needs_verbatim_antecedent(title, summary):
    item = report(title, summary)
    raw = title + "\n" + summary
    assert factual_excerpt(item) == raw
    assert source_sentences(item) == [raw]
    assert not publishable_excerpt(item, summary)
    assert (item.title, item.summary) == (title, summary)


@pytest.mark.parametrize(
    ("title", "summary"),
    [
        (TITLE, "Tehran blamed the US for a drone strike in Iraq that killed four Iranians."),
        (TITLE, "Tehran blamed the US for the attack on an air base in Iraq."),
        ("Union announces port strike", "The minister blamed port managers for the strike."),
        (
            "Refinery repairs take longer than expected",
            "The operator accepted full responsibility.",
        ),
        (
            "Drone strike disrupts refinery output",
            "The operator expects full output to resume on Friday.",
        ),
    ],
)
def test_independent_lead_and_unrelated_responsibility_remain_standalone(title, summary):
    item = report(title, summary)
    assert not macro_geography_context(item)
    assert factual_excerpt(item) == summary


def test_stale_cached_lead_cannot_reappear_without_its_event():
    item = report()
    item.source_excerpt = item.summary
    item.translated_excerpt = "中东局势紧张，德黑兰指责美国发动袭击。"
    assert checked_excerpt(item) == ("", "")
    item.source_excerpt = factual_excerpt(item)
    translation = (
        "四名伊朗人在伊拉克的一次无人机袭击中丧生。德黑兰将这次袭击归咎于美国，中东紧张局势升级。"
    )
    item.translated_excerpt = translation
    assert checked_excerpt(item) == (TITLE + "\n" + LEAD, translation)
    output, rows = grounded_text(translation, [item])
    assert output and len(rows) == 1
    row = dict(rows[0], macro_topic="中东局势")
    assert _verified_grounding_row(SimpleNamespace(text=output), row)
    assert not _verified_grounding_row(SimpleNamespace(text=output), dict(row, excerpt=LEAD))


def test_unpublishable_context_does_not_expose_the_bare_attribution():
    item = report(summary=LEAD + " " + "very " * 200 + "quickly.")
    assert not macro_geography_context(item)
    assert factual_excerpt(item) == item.title
    assert item.summary not in source_sentences(item)
    item = report(title=TITLE + "...")
    assert not factual_excerpt(item)
    assert item.summary not in source_sentences(item)


def test_macro_binding_does_not_change_company_eligibility():
    item = report()
    company = NewsItem(item.title, item.published_at, item.url, item.source, summary=item.summary)
    assert publishable_excerpt(company, company.summary)
    assert not macro_geography_context(company)
