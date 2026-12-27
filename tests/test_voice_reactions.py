from datetime import UTC, datetime

import pytest

from src.collectors.figures import FigureBundle, FigureMention
from src.processors.figure_filter import filter_one, translation_window
from src.processors.news_selection import factual_excerpt


def _bundle(title, snippet=""):
    item = FigureMention(title, snippet, datetime(2026, 12, 22, tzinfo=UTC), "https://example.org/news", "Source")
    return FigureBundle("Maya Chen", "query", "Maya Chen", [item])


@pytest.mark.parametrize("title", [
    "Maya Chen Calls It ‘A Proud Milestone’ as Atlas Opens New Clinics Under Its $3 Billion Commitment - Source",
    "Maya Chen called it ‘a disappointment’ as the airline cuts flights by 10%",
    'Bank CEO Maya Chen describes it as “a great day” as Summit increases lending',
])
def test_audited_before_translation_or_scoring(title):
    data = _bundle(title)
    assert not translation_window(data)
    summary = filter_one(data, client=object())
    assert not summary.items
    assert summary.verification_audit[0]["decisions"][0]["reason"] == "reaction_only"


@pytest.mark.parametrize("title", [
    "Maya Chen calls it ‘a risk to liquidity’ as Atlas opens new clinics",
    "Maya Chen calls it ‘a milestone for patient safety’ as Atlas opens new clinics",
    "Maya Chen calls it ‘a major win’ and promises to add 200 jobs as Atlas opens new clinics",
    "Maya Chen calls it ‘a major win’ as she announces plans to cut prices",
    "Maya Chen calls it ‘a major win’ as Atlas opens new clinics, but warns of staff shortages",
    "Maya Chen called it ‘a major win’ as Atlas opened new clinics, pledging to reduce costs",
    "Maya Chen calls it ‘a major win’ as soon as the regulator approves the merger",
    "Maya Chen calls it ‘a 30% cost reduction’ as Atlas opens new clinics",
])
def test_speaker_decisions_scope_and_risks_still_reach_scoring(title):
    data = _bundle(title)
    assert translation_window(data) == data.items


def test_recovery_still_allows_a_separate_statement_from_the_same_report():
    statement = "Maya Chen warns that staffing costs could rise next year."
    data = _bundle("Maya Chen calls it ‘a great day’ as Atlas opens a clinic", statement)
    item, = translation_window(data)
    assert factual_excerpt(item) == statement
