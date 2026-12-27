"""人物补译只使用获选原文，不能通过补译增加事实、改变语气或转移署名。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.collectors.figures import FigureBundle, FigureMention
from src.processors import figure_filter as ff
from src.processors.edition_review import EditionReview
from src.processors.news_selection import factual_excerpt
from src.processors.thesis.extractor import _verified_grounding_row
from src.processors.translation_guard import translation_errors
from src.processors.translator import translate_in_place_news

SOURCE = "Sam Altman calls for earlier and lower-cost access to AI tools as threats increase."
CHINESE = "Sam Altman 呼吁，随着威胁增加，应让用户更早、以更低的成本用上AI工具。"
GPU = "Sam Altman says GPUs are useful."
GOOD = "Sam Altman 表示 GPU 有用。"


def _mention(title, index=1, snippet=""):
    return FigureMention(title, snippet, datetime(2026, 12, 25, tzinfo=UTC),
                         f"https://example.org/{index}", "Source")


def _bundle(*items):
    return FigureBundle("奥特曼", "Sam Altman", "Sam Altman", list(items))


def _model(*replies):
    return SimpleNamespace(chat=Mock(side_effect=[SimpleNamespace(text=t, error=None) for t in replies]))


@pytest.mark.parametrize("dash", ["-", "‐", "‑"])
def test_hyphenated_cost_is_a_comparison_in_a_request(dash):
    item = _mention(SOURCE.replace("-", dash) + " - Source")
    model = _model("▦ 1: " + CHINESE, "1: 4")
    translate_in_place_news([item], client=model)
    assert "更低的成本" in model.chat.call_args.kwargs["task_extra"]
    assert item.translated_excerpt == CHINESE + " - Source"
    result = ff.filter_one(_bundle(item), client=model)
    assert model.chat.call_count == 2 and not result.error
    point, = result.items
    assert "更早" in point.text and "更低的成本" in point.text
    assert "呼吁" not in point.text and "Sam Altman" not in point.text
    assert _verified_grounding_row(point, point.evidence[0])
    assert EditionReview().accept("figures", point)


@pytest.mark.parametrize(("before", "after", "reason"), [
    ("更早", "更晚", "comparative_time"),
    ("更低", "更高", "comparative_cost"),
    ("更低", "原来", "comparative_cost"),
    ("呼吁", "宣布", "advocacy"),
    ("呼吁", "呼吁，工具已经降价", "cut"),
    ("威胁增加", "威胁减弱，开支增加", "threat_direction"),
    ("AI工具", "3款AI工具", "quantities_or_units"),
])
def test_request_still_needs_all_conditions_with_the_correct_direction(before, after, reason):
    assert reason in translation_errors(SOURCE, CHINESE.replace(before, after))


def test_comparison_does_not_remove_distinct_price_cuts_or_verbs():
    assert "cut" in translation_errors("Officials lower costs.", "官员的成本更低。")
    both = "Sam Altman offers lower-cost tools and cuts fees."
    assert "cut" in translation_errors(both, "Sam Altman 提供更便宜的工具。")
    assert not translation_errors(both, "Sam Altman 提供更便宜的工具，并下调费用。")
    assert not translation_errors("Sam Altman says lower-cost tools are useful.", "Sam Altman 表示价格更低的工具很有用。")


def test_repeating_the_same_error_switches_to_a_short_source_only_repair():
    item = _mention(GPU)
    wrong = "▦ 1: Sam Altman 表示 CPU 有用。"
    model = _model(wrong, "1: 4", wrong, "▦ 1: " + GOOD)
    translate_in_place_news([item], client=model, max_attempts=1)
    result = ff.filter_one(_bundle(item), client=model)
    assert model.chat.call_count == 4
    repair, retry = [call.args[0] for call in model.chat.call_args_list[-2:]]
    assert "CPU" in repair and "CPU" not in retry
    assert GPU in retry and "缩写" in retry
    assert result.items[0].text == "GPU 有用。" and not result.error
    assert result.verification_audit[1]["recovered"] == 1 and not item.translation_diagnostic


@pytest.mark.parametrize(("title", "reason"), [
    ("A company sells chips. Sam Altman says renting them could be big - Source", "dependent_reported_claim"),
    ("Markets turn. Sam Altman says these could be useful.", "dependent_reported_claim"),
    ("Sam Altman said Jane Smith was creative but never bought shares.", "ambiguous_trade_actor"),
])
def test_reporter_context_cannot_be_published_as_personal_speech(title, reason):
    item = _mention(title)
    bundle = _bundle(item)
    assert ff._screen(item, bundle) == reason
    assert ff.translation_window(bundle) == []
    model = _model()
    result = ff.filter_one(bundle, client=model)
    assert not result.items and not model.chat.called
    assert result.verification_audit[0]["decisions"][0]["reason"] == reason


def test_a_self_contained_same_source_alternative_remains_eligible():
    title = "A company sells chips. Sam Altman says renting them could be big - Source"
    item = _mention(title, snippet=title.removesuffix(" - Source") + ". " + GPU)
    assert ff.translation_window(_bundle(item)) == [item]
    assert factual_excerpt(item) == GPU


@pytest.mark.parametrize("title", [
    "Sam Altman said Jane Smith was creative but Jane Smith never bought shares.",
    "Sam Altman says renting GPUs could be useful.",
    "Chip costs matter. Sam Altman says it is important to invest in AI.",
])
def test_distinct_subjects_and_standalone_claims_are_not_screened_as_ambiguous(title):
    item = _mention(title)
    assert ff.translation_window(_bundle(item)) == [item]


@pytest.mark.parametrize("already_verified", [False, True])
def test_same_day_reprints_use_at_most_one_repair_and_keep_the_verified_links_score(already_verified):
    first, second = _mention(GPU), _mention(GPU, 2)
    if already_verified:
        second.source_excerpt, second.translated_excerpt = GPU, GOOD
    model = _model("1: 5\n2: 4", "▦ 1: " + GOOD)
    result = ff.filter_one(_bundle(first, second), client=model)
    assert model.chat.call_count == (1 if already_verified else 2)
    if not already_verified:
        assert model.chat.call_args.args[0].count(GPU) == 1
    assert not result.error and not result.translation_failure_count
    point, = result.items
    assert (point.source_url, point.score) == ((second.url, 4) if already_verified else (first.url, 5))
    assert not getattr(first if already_verified else second, "translated_excerpt", "")
    assert len(result.verification_audit[0]["decisions"]) == 2


def test_another_reporting_day_cannot_resolve_todays_translation():
    first, second = _mention(GPU), _mention(GPU, 2)
    second.published_at += timedelta(days=1)
    second.source_excerpt, second.translated_excerpt = GPU, GOOD
    model = _model("1: 5\n2: 4", None, None)
    result = ff.filter_one(_bundle(first, second), client=model)
    assert model.chat.call_count == 3
    assert result.translation_failure_count == 1 and result.items[0].source_url == second.url
