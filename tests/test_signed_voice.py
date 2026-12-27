"""All attribution frames share the same byline contract."""

from datetime import UTC, datetime

import pytest
from bs4 import BeautifulSoup

from src.processors.figure_filter import FigureKeyPoint, FigureSummary, assign_footnotes
from src.processors.signed_voice import signed_text, unresolved_credit
from src.renderer.render import render_email

BODY = "季度订单可能下降，尚未取消扩建计划。"


@pytest.mark.parametrize("prefix", [
    "在我看来，", "依周芮之见，", "周芮的看法是，", "我认为，", "在其看来，",
    "周芮表示，", "周芮指出：", "周芮对分析师说，", "周芮在接受采访时强调，", "周芮告诉股东，",
    "他还补充道，", "该公司首席执行官称，", "南方银行董事长周芮认为，", "周芮（首席执行官）警告称，",
    "在周芮看来，", "据周芮介绍，", "周芮：", "据《经济日报》报道，周芮表示，",
    "在发布会上，周芮明确表示，", "向投资者表示，", "首席执行官周芮提醒，", "Rae Zhou said ",
])
def test_same_message_different_reporting_frames(prefix):
    text = signed_text(prefix + BODY, "周芮", person_en="Rae Zhou")
    assert text == BODY
    assert not unresolved_credit(text, "周芮")
    assert signed_text(text, "周芮") == text


def test_treat_separate_speakers_and_negation_as_meaning_not_decoration():
    assert signed_text("她与周芮讨论了融资进度。", "周芮") == "她与周芮讨论了融资进度。"
    assert signed_text("周芮称赞了供应商。", "周芮") == "周芮称赞了供应商。"
    assert signed_text("周芮说服董事会继续投资。", "周芮") == "周芮说服董事会继续投资。"
    assert signed_text("周芮预计订单会增加。", "周芮") == "预计订单会增加。"
    assert signed_text("周芮否认曾表示订单已取消。", "周芮") == "否认曾表示订单已取消。"
    assert not unresolved_credit("否认曾表示，订单已取消。", "周芮")
    assert unresolved_credit("否认曾表示订单已取消。王明说，订单减少。", "周芮")
    for ambiguous in ["王明表示，订单会增加。", "周芮并未表示会取消订单。"]:
        assert unresolved_credit(signed_text(ambiguous, "周芮"), "周芮")


def test_same_summary_gets_one_credit_after_all_points_in_manual_previews():
    lines = ["首席执行官周芮表示，过度投资可能带来风险。", "周芮告诉记者，融资计划不变。"]
    points = [FigureKeyPoint(line, f"https://example.org/{i}", "News") for i, line in enumerate(lines)]
    groups = [FigureSummary("周芮", "Rae Zhou", items=points)]
    html = render_email(signals=[], figures=[True], figure_summaries=groups,
                        figure_footnotes=assign_footnotes(groups), generated_at=datetime(2026, 7, 2, tzinfo=UTC))
    quotes = BeautifulSoup(html, "html.parser").select("blockquote")
    assert [q.get_text(strip=True) for q in quotes] == ["过度投资可能带来风险。[1]", "融资计划不变。[2]"]
    assert quotes[-1].find_next_sibling().get_text(strip=True) == "周芮"
    assert quotes[0].parent.get_text(strip=True).count("周芮") == 1
    assert [p.text for p in points] == lines


def test_avoid_followup_attribution_and_keep_conditional():
    text = "周芮称需求仍在增长。她还指出，如果利率上涨，扩建可能延期。"
    assert signed_text(text, "周芮") == "需求仍在增长。如果利率上涨，扩建可能延期。"


@pytest.mark.parametrize("other", [
    "另一家公司的董事长指出，", "在王明看来，", "王明直言，", "王明认为，",
])
def test_do_not_transfer_someone_elses_opinion_to_the_byline(other):
    body = signed_text("周芮说，" + other + BODY, "周芮")
    assert body == other + BODY
    assert unresolved_credit(body, "周芮")


@pytest.mark.parametrize("frame", [
    "周芮谈到{}时说，", "周芮在谈及{}时表示，", "该公司董事长被问到{}时坦言：",
    "周芮被问及{}时回答，", "在谈及{}时，周芮指出，", "当被问及{}时，她回应称，", "提到{}时说，",
    "周芮在发布会上谈论{}时告诉记者，", "本人说起{}时强调，",
])
def test_topic_belongs_to_the_statement_even_when_the_reporting_clause_moves(frame):
    topic = "8%的年度增长目标"
    body = "今年可能无法实现。"
    result = signed_text(frame.format(topic) + body, "周芮")
    assert result == "关于8%的年度增长目标，今年可能无法实现。"
    assert not unresolved_credit(result, "周芮")
    assert signed_text(result, "周芮") == result


def test_topic_does_not_erase_the_force_of_the_statement_or_duplicate_its_subject():
    assert signed_text("周芮谈及新厂时否认已签约。", "周芮") == "关于新厂，否认已签约。"
    assert signed_text("周芮谈到租金时说，租金可能下调。", "周芮") == "租金可能下调。"
    assert unresolved_credit("一项尚未获批的投资计划时说，明年将复议。", "周芮")
    assert not unresolved_credit("可实时说明设备状态。", "周芮")


def test_previous_signed_topic_replays_under_its_original_version():
    from src.processors.news_presentation import PRESENTATION_VERSION, replay_presentation

    original = "Rae Zhou says borrowing costs may rise."
    binding = {"person": "周芮", "person_en": "Rae Zhou", "excerpt": original, "kind": "named_speech"}
    row = dict(presentation_speaker="周芮", speaker_attribution=binding, excerpt=original)
    text = "周芮谈到融资时说，借款成本可能上涨。"
    assert replay_presentation(text, dict(row, presentation_version=28)) == "融资时说，借款成本可能上涨。"
    assert replay_presentation(text, dict(row, presentation_version=PRESENTATION_VERSION)) == "关于融资，借款成本可能上涨。"
