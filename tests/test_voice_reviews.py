"""A review can save work on the same source, never create publication history."""

import json
import re
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.collectors.figures import FigureBundle, FigureMention
from src.processors.editorial_history import EditorialHistory
from src.processors.figure_filter import filter_one, translation_window
from src.processors.voice_reviews import VoiceReviews, review_key

TODAY = date(2026, 12, 22)
TIME = datetime(2026, 12, 22, 2, tzinfo=UTC)
TITLE = "Jane Smith says demand for servers may rise."
OTHER = "Jane Smith says the company will expand production."


def bundle(*titles):
    items = [
        FigureMention(title, "", TIME, f"https://example.com/report/{i}", "Source")
        for i, title in enumerate(titles or (TITLE,))
    ]
    return FigureBundle("Jane Smith", "query", "Jane Smith", items)


def response(text):
    return SimpleNamespace(text=text, error=None)


def client(text):
    return SimpleNamespace(chat=Mock(return_value=response(text)))


@pytest.mark.parametrize("score", [1, 2, 3])
def test_decline_only_survives_commit_and_expires_without_refresh(tmp_path, score):
    path = tmp_path / "history.json"
    today = EditorialHistory(path, TODAY)
    model = client(f"1: {score}")
    result = filter_one(bundle(), client=model, history=today)
    assert model.chat.call_count == 1 and not result.items and not result.error
    today.capture(None, [result])
    assert not today.rows and not today.context("figures", "Jane Smith")
    assert not list(tmp_path.iterdir())
    assert translation_window(bundle(), history=EditorialHistory(path, TODAY))

    today.commit()
    assert json.loads(path.read_text()) == []
    records = json.loads(today.voice_reviews.path.read_text())
    key, = records
    assert re.fullmatch("[0-9a-f]{64}", key)
    assert records[key] == TODAY.isoformat()

    for days in (1, 6):
        later = EditorialHistory(path, TODAY + timedelta(days=days))
        assert not translation_window(bundle(), history=later)
        assert not later.duplicate("figures", "Jane Smith", TITLE)
        skipped = filter_one(bundle(), client=model, history=later)
        assert model.chat.call_count == 1
        assert not skipped.items and not skipped.error and not skipped.failure_kind
        assert skipped.verification_audit[0]["screened"][0]["reason"] == "previously_declined"
        later.commit()

    expired = EditorialHistory(path, TODAY + timedelta(days=7))
    assert translation_window(bundle(), history=expired)
    filter_one(bundle(), client=model, history=expired)
    assert model.chat.call_count == 2


def test_only_declined_item_skips_scoring_and_only_published_item_enters_history(tmp_path):
    path = tmp_path / "history.json"
    history = EditorialHistory(path, TODAY)
    accepted = "Jane Smith 表示公司将在下季度扩大服务器产能。"
    result = filter_one(bundle(TITLE, accepted), client=client("1: 2\n2: 4"), history=history)
    point, = result.items
    assert point.history_text == accepted
    history.capture(None, [result])
    history.commit()

    tomorrow = EditorialHistory(path, TODAY + timedelta(days=1))
    assert [row["text"] for row in tomorrow.rows] == [accepted]
    assert TITLE not in tomorrow.context("figures", "Jane Smith")
    data = bundle(TITLE, accepted)
    assert translation_window(data, history=tomorrow) == data.items[1:]
    model = client("1: 4")
    repeated = filter_one(data, client=model, history=tomorrow)
    payload = model.chat.call_args.args[0]
    assert accepted in payload and TITLE not in payload
    assert not repeated.items  # Rejected by the independent published history.


@pytest.mark.parametrize(("field", "value"), [
    ("title", OTHER),
    ("snippet", "New background on the order."),
    ("url", "https://example.com/report/revised"),
    ("source", "Other source"),
    ("source_body", "New evidence from the original interview."),
    ("published_at", TIME + timedelta(hours=1)),
    ("source_published_at", TIME.isoformat()),
])
def test_changed_source_is_scored_again(tmp_path, field, value):
    path = tmp_path / "history.json"
    history = EditorialHistory(path, TODAY)
    model = client("1: 2")
    filter_one(bundle(), client=model, history=history)
    history.commit()
    tomorrow = EditorialHistory(path, TODAY + timedelta(days=1))
    changed = bundle()
    setattr(changed.items[0], field, value)
    assert translation_window(changed, history=tomorrow) == changed.items
    filter_one(changed, client=model, history=tomorrow)
    assert model.chat.call_count == 2


def test_key_scopes_speaker_claim_and_rubric_but_not_translation():
    item, = bundle().items
    key = review_key("Jane Smith", item, TITLE, "v1")
    assert key != review_key("John Smith", item, TITLE, "v1")
    assert key != review_key("Jane Smith", item, OTHER, "v1")
    assert key != review_key("Jane Smith", item, TITLE, "v2")
    item.translated_excerpt = "不会写入复核记录的译文。"
    assert key == review_key("Jane Smith", item, TITLE, "v1")


@pytest.mark.parametrize("reply", [None, "1: 2", "1: 2\n1: 3\n2: 2", "1: 1\n2: 8"])
def test_provider_failure_or_incomplete_scores_never_cache_even_one_low_score(tmp_path, reply):
    history = EditorialHistory(tmp_path / "history.json", TODAY)
    data = bundle(TITLE, OTHER)
    model = client(reply)
    if reply is None:
        model.chat.side_effect = TimeoutError("offline")
    result = filter_one(data, client=model, history=history)
    assert result.processing_error and model.chat.call_count == 2
    assert not history.voice_reviews.records
    history.commit()
    tomorrow = EditorialHistory(history.path, TODAY + timedelta(days=1))
    assert translation_window(data, history=tomorrow) == data.items


@pytest.mark.parametrize("reply", ["▦ 1: no | ordinary", "▦ 1: no | score=4 | ordinary"])
def test_legacy_no_without_explicit_low_score_cannot_block_reconsideration(tmp_path, reply):
    history = EditorialHistory(tmp_path / "history.json", TODAY)
    model = client(reply)
    filter_one(bundle(), client=model, history=history)
    assert model.chat.called and not history.voice_reviews.records


def test_unavailable_translation_is_not_a_decline(tmp_path):
    history = EditorialHistory(tmp_path / "history.json", TODAY)
    model = SimpleNamespace(chat=Mock(side_effect=[response("1: 4"), TimeoutError(), TimeoutError()]))
    result = filter_one(bundle(), client=model, history=history)
    assert result.translation_failure_count == 1 and model.chat.call_count > 1
    assert not history.voice_reviews.records
    history.commit()
    tomorrow = EditorialHistory(history.path, TODAY + timedelta(days=1))
    assert translation_window(bundle(), history=tomorrow)


@pytest.mark.parametrize("corrupt", [b"{", b"[]", b"null", b"\xff"])
def test_corrupted_cache_is_optional_and_replaceable(tmp_path, corrupt):
    path = tmp_path / "reviews.json"
    path.write_bytes(corrupt)
    reviews = VoiceReviews(path)
    assert not reviews.records
    reviews.record("a" * 64, TODAY)
    reviews.commit(TODAY)
    assert VoiceReviews(path).contains("a" * 64, TODAY)


def test_invalid_future_and_expired_rows_do_not_suppress_valid_sources(tmp_path):
    path = tmp_path / "reviews.json"
    path.write_text(json.dumps({
        "a" * 64: TODAY.isoformat(),
        "b" * 64: None,
        "c" * 64: "bad date",
        "d" * 64: (TODAY + timedelta(days=1)).isoformat(),
        "e" * 64: (TODAY - timedelta(days=7)).isoformat(),
        TITLE: TODAY.isoformat(),
    }))
    reviews = VoiceReviews(path)
    assert reviews.contains("a" * 64, TODAY)
    assert not reviews.contains(TITLE, TODAY)
    assert not any(reviews.contains(letter * 64, TODAY) for letter in "bcde")
    reviews.commit(TODAY)
    assert json.loads(path.read_text()) == {"a" * 64: TODAY.isoformat()}


def test_cache_keeps_newer_declines_when_full(tmp_path, monkeypatch):
    monkeypatch.setattr("src.processors.voice_reviews._LIMIT", 2)
    path = tmp_path / "reviews.json"
    reviews = VoiceReviews(path)
    for age, key in enumerate(("a" * 64, "b" * 64, "c" * 64)):
        reviews.record(key, TODAY - timedelta(days=age))
    reviews.commit(TODAY)
    assert set(VoiceReviews(path).records) == {"a" * 64, "b" * 64}


def test_cache_write_failure_does_not_break_publication_history(tmp_path):
    history = EditorialHistory(tmp_path / "history.json", TODAY)
    history.voice_reviews.path.mkdir()
    history.voice_reviews.record("a" * 64, TODAY)
    history.remember("figures", "Jane Smith", OTHER)
    history.commit()
    assert EditorialHistory(history.path, TODAY).duplicate("figures", "Jane Smith", OTHER)


def test_article_already_used_in_other_section_leaves_room_for_new_statement(tmp_path):
    text = "Jane Smith says the costs of financing 'new offices' could reach $200 million next year"
    report = text.replace("costs", "cost").replace("'new offices'", "‘new offices’") + " - Source"
    path = tmp_path / "history"
    h = EditorialHistory(path, TODAY)
    h.voice_reviews.cover_reports([{"excerpt": text, "source_name": "Publisher", "published_at": TIME.isoformat()}], TODAY)
    model = client("1: 4")
    result = filter_one(bundle(report), client=model, history=h)
    assert result.verification_audit[0]["screened"][0]["reason"] == "already_covered"
    assert not result.items and not result.error and not model.chat.called
    modified = bundle(report, report.replace("$200", "$300"), report.replace("could", "could not"),
                      report.replace("offices", "schools"), OTHER)
    assert translation_window(modified, history=h) == modified.items[1:]
    h.commit()
    restored = EditorialHistory(path, TODAY + timedelta(days=1))
    assert not translation_window(bundle(report), history=restored)
    assert "Smith" not in restored.voice_reviews.path.read_text()
    revised = bundle(report)
    revised.items[0].published_at += timedelta(days=1)
    assert translation_window(revised, history=restored) == revised.items


@pytest.mark.parametrize("when", ["", "unknown", "2026-12-22", "09:32:06", None])
def test_incomplete_publication_date_does_not_block_different_sections(tmp_path, when):
    h = EditorialHistory(tmp_path / "history", TODAY)
    h.voice_reviews.cover_reports([{"excerpt": TITLE, "published_at": when}], TODAY)
    assert translation_window(bundle(), history=h)
