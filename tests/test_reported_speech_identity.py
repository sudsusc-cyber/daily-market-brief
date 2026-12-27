"""A credit can move around a quote. The people and facts in it cannot."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.collectors.figures import FigureBundle, FigureMention
from src.processors import figure_filter
from src.processors.translation_guard import translation_errors
from src.processors.translator import translate_in_place_news

# Synthetic fixture. A headline with a claim on each side of the credit.
REPORT = (
    "‘A new phase for robotics’: Satya Nadella warns ‘the risks are real’ "
    "as he calls for corporate support"
)
TRANSLATION = "萨提亚·纳德拉说，机器人进入了新阶段。他警告，风险确实存在。他呼吁企业提供支持。"


def test_translation_keeps_original_credit_until_verification_then_signs_only_once():
    item = FigureMention(
        REPORT + " - Source",
        "",
        datetime(2026, 12, 27, tzinfo=UTC),
        "https://example.org/speech",
        "Source",
    )
    client = SimpleNamespace(
        chat=Mock(
            side_effect=[
                SimpleNamespace(text=t, error=None) for t in ["▦ 1: " + TRANSLATION, "1: 4"]
            ]
        )
    )
    translate_in_place_news([item], client=client)
    bundle = FigureBundle("纳德拉", "Satya Nadella", "Satya Nadella", [item])
    result = figure_filter.filter_one(bundle, client=client)
    assert client.chat.call_count == 2 and not result.translation_failure_count
    (point,) = result.items
    assert item.translated_excerpt == TRANSLATION + " - Source"
    assert point.evidence[0]["excerpt"] == item.title
    assert point.text.startswith("机器人进入了新阶段")
    assert "纳德拉" not in point.text and "风险确实存在" in point.text


@pytest.mark.parametrize("reporting", ["称", "警告", "指出", "表示", "说"])
def test_quote_first_or_credit_first(reporting):
    assert not translation_errors(REPORT, TRANSLATION.replace("说", reporting, 1))
    source = "Jamie Dimon warned that Apple supports Microsoft."
    assert not translation_errors(source, f"苹果支持微软，杰米·戴蒙{reporting}。")


@pytest.mark.parametrize(
    "name",
    [
        "Alex Nadella",
        "Nadella",
        "O'Satya Nadella",
        "O’Satya Nadella",
        "Satya Nadella Jr.",
        "Satya Nadella-Smith",
        "CEO",
    ],
)
def test_substring_surname_or_title_cannot_identify_a_registered_speaker(name):
    assert translation_errors(REPORT.replace("Satya Nadella", name), TRANSLATION)


@pytest.mark.parametrize("name", ["艾利克斯·纳德拉说，", "李某说，", "他说，", ""])
def test_speaker_must_not_be_replaced_or_removed(name):
    assert translation_errors(REPORT, TRANSLATION.replace("萨提亚·纳德拉说，", name))


def test_compare_claims_on_both_sides_of_the_credit():
    source = "‘Apple supports Microsoft’: Jamie Dimon warns ‘Google faces 3 risks’"
    good = "杰米·戴蒙表示，苹果支持微软。他警告，谷歌面临3项风险。"
    assert not translation_errors(source, good)
    assert "entity_order" in translation_errors(
        source, good.replace("苹果支持微软", "微软支持苹果")
    )
    assert "entity:Google" in translation_errors(source, good.replace("谷歌", ""))
    assert "quantities_or_units" in translation_errors(source, good.replace("3", "4"))


def test_a_request_after_a_quoted_statement_cannot_disappear():
    assert "advocacy" in translation_errors(REPORT, TRANSLATION.replace("他呼吁企业提供支持。", ""))
    assert "advocacy" in translation_errors(REPORT, TRANSLATION.replace("他呼吁企业", "企业已经"))


def test_another_person_introducing_the_quote_is_not_the_named_speaker():
    assert translation_errors("James Foster says " + REPORT, TRANSLATION)


@pytest.mark.parametrize("intro", [
    "杰米·戴蒙谈到6%的销售税时说",
    "杰米·戴蒙在谈及6%的销售税时表示",
    "被问到6%的销售税时，杰米·戴蒙指出",
    "杰米·戴蒙就6%的销售税表示",
])
def test_topic_can_move_with_a_named_speaker(intro):
    source = "‘Demand could fall,’ Jamie Dimon says of a 6% sales tax."
    translated = f"{intro}，需求可能下滑。"
    assert not translation_errors(source, translated)
    assert translation_errors(source, translated.replace("6%", "9%"))
    assert translation_errors(source, translated.replace("杰米·戴蒙", "山姆·奥特曼"))


def test_topical_attribution_checks_the_claim_and_the_topic():
    source = "‘Apple supports Microsoft,’ Jamie Dimon says of Google."
    translated = "杰米·戴蒙在谈到谷歌时表示，苹果支持微软。"
    assert not translation_errors(source, translated)
    assert "entity_order" in translation_errors(source, translated.replace("苹果支持微软", "微软支持苹果"))
    assert "entity:Google" in translation_errors(source, translated.replace("谷歌", "供应商"))
