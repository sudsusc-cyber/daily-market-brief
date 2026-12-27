"""A second scoring window cannot hide a failure or spend unbounded retries."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.collectors import news_context
from src.collectors.figures import FigureBundle, FigureMention
from src.processors.figure_filter import _RecoveryBudget, filter_all, filter_one

NOW = datetime(2026, 12, 22, tzinfo=UTC)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(news_context, "enrich_speaker_context", lambda *a, **kw: None)


def _bundle(name="Sam Altman", *, translated=True):
    first = FigureMention(f"{name} says GPUs are useful.", "", NOW, "https://example.com/first", "Source")
    extra = FigureMention(f"{name} says CPUs are useful.", "", NOW, "https://example.com/extra", "Source")
    if translated:
        extra.source_excerpt = extra.title
        extra.translated_excerpt = f"{name} 表示 CPU 有用。"
    return FigureBundle(name, "query", name, [first, extra])


def _model(*replies):
    return SimpleNamespace(chat=Mock(side_effect=[
        text if isinstance(text, Exception) else SimpleNamespace(text=text, error=None if text else "timeout")
        for text in replies
    ]))


@pytest.mark.parametrize("score", [2, 5])
def test_unrelated_backfill_cannot_clear_a_failed_translation(score):
    model = _model("1: 5", None, None, f"1: {score}")
    result = filter_one(_bundle(), client=model, max_items=1)
    assert len(result.items) == int(score == 5)
    assert result.translation_failure_count == 1
    assert result.failure_kind == "translation" and not result.processing_error
    assert "translation_unavailable" in result.error
    assert [row["phase"] for row in result.verification_audit].count("candidate_backfill") == 1


def test_successful_backfill_repair_only_retains_the_failed_attempt_in_audit():
    model = _model("1: 2", "1: 5", None, "▦ 1: Sam Altman 表示 CPU 有用。")
    result = filter_one(_bundle(translated=False), client=model, max_items=1)
    assert result.items[0].text == "CPU 有用。"
    assert not result.error and not result.failure_kind and not result.content_rejections
    recovery, = [r for r in result.verification_audit if r["phase"] == "translation_recovery"]
    assert recovery["recovered"] == 1 and len(recovery["attempts"]) == 2


@pytest.mark.parametrize("failure", [None, TimeoutError("timeout"), "1: 4\n1: 4"])
def test_one_extra_request_does_not_fund_a_retry_or_an_outage_recovery(failure):
    bundle = _bundle("黄仁勋", translated=False)
    bundle.items[1].title = "黄仁勋明确表示将投资100亿美元建设数据中心。"
    model = _model("1: 2", failure, "1: 5")
    budget = _RecoveryBudget(selection_calls=1)
    result = filter_one(bundle, max_items=1, client=model, recovery_budget=budget)
    assert model.chat.call_count == 2 and budget.selection_calls == 0
    assert not result.items and result.processing_error and result.failure_kind == "processing"


def test_retry_is_charged_to_the_shared_budget_and_other_people_keep_their_first_result():
    bundles = [_bundle(), _bundle("Lisa Su")]
    model = _model("1: 2", "1: 2", "bad", "1: 4", "1: 5")
    budget = _RecoveryBudget(selection_calls=2)
    first, second = filter_all(bundles, client=model, max_items=1, recovery_budget=budget)
    assert model.chat.call_count == 4 and budget.selection_calls == 0
    assert first.items[0].score == 4 and not first.error
    assert not second.items and not second.error
    assert not any(r["phase"] == "candidate_backfill" for r in second.verification_audit)


def test_screened_backfill_does_not_spend_a_scoring_request():
    blocked = _bundle()
    blocked.items[1].speaker_date_required = True
    budget = _RecoveryBudget(selection_calls=1)
    model = _model("1: 2", "1: 2", "1: 5")
    first, second = filter_all([blocked, _bundle("Lisa Su")], client=model, max_items=1, recovery_budget=budget)
    assert not first.items and second.items[0].score == 5
    assert budget.selection_calls == 0 and model.chat.call_count == 3


def test_processing_failure_does_not_erase_an_earlier_translation_failure():
    model = _model("1: 5", None, None, None)
    result = filter_one(_bundle(), client=model, max_items=1, recovery_budget=_RecoveryBudget(selection_calls=1))
    assert result.processing_error == "timeout" and result.failure_kind == "processing"
    assert result.translation_failure_count == 1
    assert "timeout" in result.error and "translation_unavailable" in result.error


@pytest.mark.parametrize("day_change", [0, 1])
def test_only_verified_identical_same_day_report_can_resolve_a_failure(day_change):
    bundle = _bundle()
    first, second = bundle.items
    second.title = second.source_excerpt = first.title
    second.translated_excerpt = "Sam Altman 表示 GPU 有用。"
    second.published_at += timedelta(days=day_change)
    model = _model("1: 5", None, None, "1: 4")
    result = filter_one(bundle, client=model, max_items=1)
    assert result.items[0].source_url == second.url
    assert result.verification_audit[0]["rejected_indexes"] == {1: "translation_unavailable"}
    assert result.translation_failure_count == day_change
    assert bool(result.error) == bool(day_change)


def test_rejected_translation_is_distinct_from_no_reply_across_two_windows():
    bundle = _bundle(translated=False)
    client = _model("1: 5", "▦ 1: Sam Altman 表示 GPU 有用，增长了30%。", None, "1: 5")
    result = filter_one(bundle, client=client, max_items=1)
    first, second = result.translation_issues
    assert (first["window"], first["index"], first["kind"]) == (1, 1, "translation_rejected")
    assert first["checks"] and "30%" not in str(first)
    assert (second["window"], second["index"], second["kind"]) == (2, 1, "translation_missing")
    assert result.translation_failure_count == 2


def test_diagnostics_distinguish_publication_limit_from_missing_statement():
    from src.processors.figure_filter import verification_outcomes

    result = filter_one(_bundle(), client=_model("1: 5", None, None, "1: 5"), max_items=1)
    assert verification_outcomes([result], [])[result.person]["publication"] == "not_selected"
    assert verification_outcomes([result], [result])[result.person]["publication"] == "published"
    assert result.translation_issues[0]["kind"] == "translation_missing"


def test_quality_message_reports_verified_categories_without_double_counting():
    from src.utils.quality_details import quality_details

    counts = dict(translation_failures=3, translation_missing=1, translation_rejected=2,
                  content_rejections=3, speaker_unverified=1, credit_unresolved=1)
    details, = quality_details({"section_health": {"figures": counts}})
    assert "未收到译文 1" in details and "译文未通过核验 2" in details
    assert "翻译处理失败" not in details
    assert "发言人归属未确认 1" in details and "正文署名未能分离 1" in details
    assert "候选核验拒绝 1" in details
