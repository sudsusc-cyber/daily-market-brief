"""Attribution depends on the supplied passage, not on an inferred office holder."""

import pytest

from src.processors.translation_attribution import attribution_errors


@pytest.mark.parametrize(
    "attributed",
    [
        "他发表的侮辱性言论",
        "其发表的侮辱性言论",
        "他所说的侮辱性言论",
        "他的侮辱性言论",
        "李明发表的侮辱性言论",
        "Jane Brown 发表的侮辱性言论",
        "Jane Brown 的侮辱性言论",
    ],
)
def test_name_in_a_lawsuit_is_not_evidence_for_the_speaker(attributed):
    source = "An aide sued the manager, alleging she heard abusive comments."
    assert "unsupported_speaker" in attribution_errors(source, f"助手起诉经理，称听到{attributed}。")


@pytest.mark.parametrize(
    "original,translated,reason",
    [
        (
            "The aide alleges she heard insulting, abusive and threatening remarks.",
            "助手称听到他发表侮辱、辱骂和威胁性言论。",
            "unsupported_speaker",
        ),
        (
            "The witness overheard offensive comments.",
            "证人听见她说了冒犯性的话。",
            "unsupported_speaker",
        ),
        (
            "The council postponed its vote amid a strike.",
            "市议会因罢工而推迟表决。",
            "unsupported_cause",
        ),
        (
            "Demand rose while the plant was closed.",
            "工厂关闭导致需求上升。",
            "unsupported_cause",
        ),
        (
            "The chief executive said deliveries were on time.",
            "CEO Jane Brown 表示按时交货。",
            "unsupported_person",
        ),
        (
            "The founder warned that margins were under pressure.",
            "创始人黄仁勋警告利润率面临压力。",
            "unsupported_person",
        ),
    ],
)
def test_unsupported_addition(original, translated, reason):
    assert reason in attribution_errors(original, translated)


@pytest.mark.parametrize(
    "original,translated",
    [
        ("The aide heard offensive remarks.", "助手听到过冒犯性言论。"),
        ("The aide heard him make offensive comments.", "助手听到他发表冒犯性言论。"),
        ("The aide heard his offensive comments.", "助手听到他的冒犯性言论。"),
        ("The aide heard the offensive comments he made.", "助手听到他所说的冒犯性言论。"),
        ("The aide heard Jane Brown's offensive comments.", "助手听到 Jane Brown 的冒犯性言论。"),
        ("She heard the comments from Jane Brown.", "她听到 Jane Brown 所说的言论。"),
        ("She heard the comments. The comments were made by the chair.", "她听到该主席发表的言论。"),
        ("The aide heard comments made by the chair.", "助手听到该主席发表意见。"),
        ("The chair made the remarks. A witness heard the remarks.", "证人听到该主席发表这些言论。"),
        ("The nurse claims he made abusive remarks.", "护士称其发表侮辱性言论。"),
        ("Rates rose amid economic uncertainty.", "在经济前景不明的背景下，利率上升。"),
        ("Rates rose while other factors were unchanged.", "其他因素不变之际，利率上升。"),
        ("The train was late during a storm due to a power outage.", "暴雨期间，列车因停电晚点。"),
        ("Jane Brown is the new CEO. The CEO says output is stable.", "Jane Brown 表示产量稳定。"),
        ("Jensen Huang says output is stable.", "黄仁勋表示产量稳定。"),
    ],
)
def test_no_overreach_when_evidence_supports_the_claim(original, translated):
    assert attribution_errors(original, translated) == []
