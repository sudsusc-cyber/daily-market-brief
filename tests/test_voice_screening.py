"""Only eligible news gets scored. A reporting date never proves the date of a speech."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.collectors.figures import FigureBundle, FigureMention
from src.collectors.news_context import _speaker_lookup_supported
from src.processors.editorial_history import EditorialHistory
from src.processors.figure_filter import filter_one, translation_window
from src.processors.speaker_attribution import attribution, source_date_error
from src.processors.thesis.extractor import _verified_grounding_row

TIME = datetime(2026, 12, 22, 18, 14, tzinfo=UTC)
CLAIM = "Jamie Dimon says the bank will expand."


def report(text=CLAIM, credit="Dallas News"):
    item = FigureMention(text + " - " + credit, text + "\xa0\xa0" + credit, TIME,
                         "https://news.google.com/rss/articles/demo-ID_1?oc=5", credit)
    item.speaker_date_required = True
    return item


def attach(*items):
    return FigureBundle("杰米·戴蒙", "query", "Jamie Dimon", list(items))


def proof(item):
    return attribution(item, "杰米·戴蒙", "Jamie Dimon", excerpt=item.title, allow_recent_reporting=True)


def test_recent_named_coverage_gets_a_label_not_a_fabricated_publication_timestamp():
    item = report()
    assert not _speaker_lookup_supported(item)
    assert source_date_error(item) == "speaker_date_unverified"
    assert attribution(item, "杰米·戴蒙", "Jamie Dimon") is None
    checked = proof(item)
    assert checked["date_basis"] == "recent_reporting" and checked["reported_at"] == TIME.isoformat()
    assert not getattr(item, "source_published_at", "")


@pytest.mark.parametrize("bad", [
    "Jamie Dimon once said credit losses could rise.",
    "Dimon says credit losses could rise.",
    "Peter Dimon says credit losses could rise.",
    "JPMorgan CEO says credit losses could rise.",
    "Jamie Dimon said in 1999 that credit losses would rise.",
    "Jamie Dimon says credit losses could ‘rise",
    "Jamie Dimon says credit losses could rise...",
    "Jamie Dimon reportedly says credit losses could rise.",
])
def test_reporting_never_recovers_these_sources(bad):
    assert not proof(report(bad))


@pytest.mark.parametrize(("field", "value"), [
    ("snippet", CLAIM + "  Anonymous"),
    ("snippet", CLAIM.replace("expand", "contract") + "  Dallas News"),
    ("snippet", ""),
    ("source", "MarketWatch"),
    ("source_published_at", "2025-02-01T12:00:00Z"),
    ("published_at", TIME.replace(tzinfo=None)),
    ("speaker_context_diagnostic", "source_date_conflict"),
    ("url", "https://news.google.com.evil.example/rss/articles/x"),
    ("url", "https://news.google.com:444/rss/articles/x"),
    ("url", "https://anyone@news.google.com/rss/articles/x"),
    ("url", "https://news.google.com/other/x"),
])
def test_missing_or_conflicting_credits_do_not_grant_a_date(field, value):
    item = report()
    setattr(item, field, value)
    assert not proof(item)


@pytest.mark.parametrize("day,allowed", [(22, False), (23, True), (24, True), (25, True), (26, False)])
def test_report_only_recency_is_based_on_beijing_and_applies_before_scoring(tmp_path, day, allowed):
    item = report()
    bundle = attach(item)
    now = date(2026, 12, day)
    assert bool(translation_window(bundle, today=now)) == allowed
    client = SimpleNamespace(chat=Mock(return_value=SimpleNamespace(text="1: 2")))
    result = filter_one(bundle, client=client, history=EditorialHistory(tmp_path / "none", now))
    assert client.chat.call_count == int(allowed)
    if not allowed:
        assert result.verification_audit[0]["screened"][0]["reason"] == "report_outside_recent_window"


def test_only_surviving_claims_are_presented_and_checked(tmp_path):
    missing, actual = report("Dimon says demand will rise."), report("Jamie Dimon says GPUs are useful.")
    missing.url += "2"
    actual.source_excerpt = actual.title
    actual.translated_excerpt = "Jamie Dimon 表示 GPU 有用。"
    history = EditorialHistory(tmp_path / "history", date(2026, 12, 23))
    client = SimpleNamespace(chat=Mock(return_value=SimpleNamespace(text="1: 4")))
    result = filter_one(attach(missing, actual), client=client, history=history)
    assert client.chat.call_count == 1 and "demand" not in client.chat.call_args.args[0]
    assert result.verification_audit[-1]["screened"][0]["reason"] == "speaker_identity_and_date_unverified"
    point, = result.items
    assert "12-23" in point.date_note and "发言日期未独立确认" in point.date_note
    row, = point.evidence
    assert _verified_grounding_row(point, row)
    assert not _verified_grounding_row(point, dict(row, source_name="MarketWatch"))
    assert not _verified_grounding_row(point, dict(row, published_at="2026-12-19T07:30:00Z"))


def test_cached_candidates_do_not_consume_the_first_translation_or_scoring_slots(tmp_path):
    from src.processors.figure_filter import _RecoveryBudget

    history = EditorialHistory(tmp_path / "history", date(2026, 12, 23))
    reports = [report(f"Jamie Dimon says the bank will add {n} branches.") for n in range(1, 7)]
    for n, item in enumerate(reports):
        item.url += str(n)
    reviewed = SimpleNamespace(chat=Mock(return_value=SimpleNamespace(text="1: 2\n2: 3\n3: 2\n4: 1\n5: 2")))
    filter_one(attach(*reports[:5]), client=reviewed, history=history)
    assert reviewed.chat.call_count == 1
    assert "2026-12-23" in reviewed.chat.call_args.args[0]
    assert "2026-12-22" not in reviewed.chat.call_args.args[0]
    assert translation_window(attach(*reports), history=history) == [reports[-1]]
    next_client = SimpleNamespace(chat=Mock(return_value=SimpleNamespace(text="1: 2")))
    budget = _RecoveryBudget()
    remaining = budget.selection_calls
    filter_one(attach(*reports), client=next_client, history=history, recovery_budget=budget)
    assert next_client.chat.call_count == 1
    assert "6 branches" in next_client.chat.call_args.args[0]
    assert budget.selection_calls == remaining


def test_do_not_guess_a_broken_decimal_or_attribute_the_reporters_comment():
    number = report("Jamie Dimon says defaults rose by 12. 8%.")
    correct = report("Jamie Dimon says defaults rose by 12.8%.")
    feeling = report("Jamie Dimon says he felt like a winner — and the bank now has a succession plan.")
    assert translation_window(attach(number, feeling, correct)) == [correct]
