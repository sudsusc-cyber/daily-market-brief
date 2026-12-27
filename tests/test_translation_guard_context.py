"""End-to-end feature checks for quoted assessments and their accompanying claims."""

import pytest

from src.processors.translation_guard import translation_errors

ASSEMBLY = "Maya Chen calls it 'a breakthrough' as Microsoft starts assembling 30 robots."


@pytest.mark.parametrize(
    "original,translated",
    [
        (
            "Alex Lee calls it 'a victory' as Google starts assembling phones in Shanghai.",
            "Alex Lee 称这是一次胜利，谷歌开始在上海组装手机。",
        ),
        (ASSEMBLY, "Maya Chen 称这是一次突破，微软开始组装 30 台机器人。"),
        (
            "Jane Lee called it “a victory” as Google starts assembling phones.",
            "Jane Lee 表示这是一次胜利，谷歌开始组装手机。",
        ),
        ("Amazon still doesn’t own Tesla shares.", "亚马逊仍不持有特斯拉股票。"),
        ("Microsoft does not own the factory.", "微软不拥有这家工厂。"),
        (
            "Jane says firms need protection as threats mount.",
            "Jane 称，随着威胁加剧，企业需要保护。",
        ),
    ],
)
def test_supported_claim(original, translated):
    assert translation_errors(original, translated) == []


@pytest.mark.parametrize(
    "translated",
    [
        "Maya Chen 称这是一次突破，微软未开始组装 30 台机器人。",
        "Maya Chen 称这是一次突破，微软将开始组装 30 台机器人。",
        "Maya Chen 称这是一次突破，微软推出 30 台机器人。",
        "Maya Chen 称这是一次突破，微软开始出售 30 台机器人。",
        "Maya Chen 称这是一次突破，开始组装 30 台机器人。",
        "Maya Chen 称这是一次突破，微软开始组装 300 台机器人。",
        "Maya Lee 称这是一次突破，微软开始组装 30 台机器人。",
        "微软开始组装 30 台机器人。",
    ],
)
def test_quoted_assessment_requires_same_speaker_actor_action_and_amount(translated):
    assert translation_errors(ASSEMBLY, translated)


@pytest.mark.parametrize(
    "original,translated",
    [
        ("Maya Chen calls it off.", "Maya Chen 称这是一次胜利。"),
        ("Jane calls for a delay.", "Jane 称这是一次延期。"),
        ("Amazon owns Tesla shares.", "亚马逊不持有特斯拉股票。"),
        ("Amazon doesn't own Tesla shares.", "亚马逊持有特斯拉股票。"),
        ("Amazon doesn't own Tesla shares.", "特斯拉不持有亚马逊股票。"),
        ("Amazon doesn't own Tesla shares.", "亚马逊没有出售特斯拉股票。"),
        ("Amazon doesn't own Tesla shares.", "亚马逊并非不持有特斯拉股票。"),
        ("Amazon doesn't sell Tesla shares.", "亚马逊不持有特斯拉股票。"),
        ("Threats mount.", "威胁缓和了。"),
        ("Threats mount.", "市场压力加剧了。"),
        ("Threats mount.", "威胁没有加剧。"),
    ],
)
def test_other_verbs_and_reversals_still_fail(original, translated):
    assert translation_errors(original, translated)


def test_fused_heading_removed_only_with_company_and_ticker():
    from src.processors.news_selection import strip_source_prefix

    summary = "Key TakeawaysExample (XYZ) reported a 12% decline."
    assert strip_source_prefix(summary) == "Example (XYZ) reported a 12% decline."
    for original in ("Key Takeaways from the event", "Key TakeawaysExample suggests growth."):
        assert strip_source_prefix(original) == original
    assert strip_source_prefix("Key TakeawaysExample (XYZ) reported 63. 5%.").endswith("63. 5%.")
    assert translation_errors("Key TakeawaysExample (XYZ) reported 63. 5%.", "Example（XYZ）公布的数字是 63.5%。")


def test_conditional_profit_and_actual_decision_are_distinct():
    text = "Microsoft said a broad release would have been profitable, but it chose not to release the model."
    good = "微软表示，广泛发布本可以盈利，但公司选择不发布该模型。"
    assert translation_errors(text, good) == []
    for bad in [good.replace("本可以盈利", "已经盈利"), good.replace("本可以盈利", "本来不会盈利"), good.replace("选择不发布", "选择发布"),
                good.replace("选择不发布", "尚未发布"), good.replace("选择不发布", "没有选择不发布"),
                good.replace("选择不发布", "决定推迟发布"), good.replace("微软", "谷歌")]:
        assert translation_errors(text, bad)
    assert not translation_errors("Japan can make chips.", "日本可以生产芯片。")


@pytest.mark.parametrize("opening", ["如果广泛发布产品，原本可以", "若发布产品，本来能", "广泛发布产品本会"])
def test_conditional_scope_can_continue_across_a_comma(opening):
    source = "Microsoft said a broad release of its product would have been profitable, but it chose not to release the product."
    assert not translation_errors(source, f"微软表示，{opening}盈利，但公司选择不发布产品。")


@pytest.mark.parametrize("clause", ["已经发布产品，原本可以盈利", "如果发布产品，已经盈利", "如果发布产品，原本可以亏损",
                                   "若不发布产品，原本可以盈利", "发布产品后，原本可以盈利"])
def test_conditional_scope_does_not_excuse_a_changed_decision(clause):
    source = "Microsoft said a broad release of its product would have been profitable, but it chose not to release the product."
    assert translation_errors(source, f"微软表示，{clause}，但公司选择不发布产品。")


def test_hypothetical_gain_is_not_a_realized_gain_or_actual_release():
    source = "The CEO said a broad release would have been minting money, but the company chose not to release it."
    good = "CEO 表示，如果大范围发布，原本可以大赚一笔，但公司选择不发布。"
    assert not translation_errors(source, good)
    for bad in (good.replace("原本可以大赚一笔", "已经大赚一笔"), good.replace("大赚一笔", "产生巨额亏损"),
                good.replace("选择不发布", "选择发布"), good.replace("原本可以", "原本不能"),
                good.replace("原本可以", "可能")):
        assert translation_errors(source, bad)
