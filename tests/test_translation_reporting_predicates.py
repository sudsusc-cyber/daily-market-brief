"""Replay rejected financial language without admitting changes to the claim."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.processors.translation_guard import translation_errors
from src.processors.translator import translate_titles

GOLD = (
    "Gold rose as the dollar slipped, with traders expecting limited near-term "
    "repercussions from US military strikes on Cuba."
)
TRANSLATED = "美元走软，金价上涨。交易员预计美国对古巴的军事打击在短期内影响有限。"


def test_credible_translation_survives_the_first_pass_without_retry():
    client = Mock()
    client.chat.return_value = SimpleNamespace(text="▦ 1: " + TRANSLATED, error=None)
    assert translate_titles([GOLD], client=client) == [TRANSLATED]
    client.chat.assert_called_once()


@pytest.mark.parametrize("source, candidate", [
    ("Analysts are expecting revenue to rise 5%.", "分析师预计营收会上升5%。"),
    ("Traders are not expecting revenue to rise 5%.", "交易员并不预期营收会上升5%。"),
    ("Microsoft is expecting approval from the Fed.", "微软预计将获得美联储批准。"),
    ("Shares closed lower.", "股价收跌。"),
    ("A policy aimed at reducing costs.", "这项政策旨在降低成本。"),
    ("Oil prices settled lower Monday after the announcement of a policy aimed at boosting demand.",
     "旨在提振需求的政策公布后，油价周一收低。"),
    ("The device ships with new hardware, complete with a sensor.", "该设备随附新硬件，并配有传感器。"),
    ("Costco’s EPS Jumped 25.8%. Take Out Tariff Refunds and Tax Breaks, and It’s 13.6%",
     "Costco的每股收益跃升25.8%。剔除关税退款和税收优惠后，这一数字为13.6%。"),
    ("Revenue jumped 5% while EPS increased 15%.", "营收上升5%，每股收益增长15%。"),
])
def test_reporting_equivalents(source, candidate):
    assert not translation_errors(source, candidate)


@pytest.mark.parametrize("source, candidate", [
    (GOLD, TRANSLATED.replace("预计", "确认")),
    (GOLD, TRANSLATED.replace("交易员", "经济学家")),
    (GOLD, TRANSLATED.replace("交易员预计", "交易员确认").replace("金价上涨", "金价预计上涨")),
    (GOLD, TRANSLATED.replace("上涨", "下跌")),
    (GOLD, TRANSLATED.replace("走软", "走强")),
    (GOLD, TRANSLATED.replace("有限", "巨大")),
    ("Analysts are expecting revenue to rise 5%.", "分析师预计营收不上升5%。"),
    ("Analysts are expecting shares to rise.", "分析师预计股价已上涨。"),
    ("Microsoft is expecting approval from the Fed.", "微软预计已获美联储批准。"),
    ("Analysts are expecting revenue to rise 5%.", "分析师预计成本稳定。营收已上升5%。"),
    ("Analysts are expecting revenue to rise 5%.", "分析师预计营收已经上升5%。"),
    ("Analysts are expecting revenue to rise 5%.", "分析师预计营收会上升6%。"),
    ("Analysts are not expecting revenue to rise 5%.", "分析师预计营收会上升5%。"),
    ("Microsoft is expecting approval from the Fed.", "微软预计消息将公布。美联储已批准。"),
    ("Microsoft is expecting approval from the Fed.", "谷歌预计将获得美联储批准。"),
    ("Shares closed lower.", "股价收高。"),
    ("The bank will lower rates.", "银行利率收低。"),
    ("A policy aimed at reducing costs.", "政策已降低成本。"),
    ("A policy aimed at reducing costs.", "这项政策旨在提高成本。"),
    ("They completed a device, complete with a sensor.", "这台设备配有传感器。"),
    ("The device ships with new hardware, complete with a sensor.", "这台设备随附新硬件。"),
    ("EPS jumped 25.8%.", "每股收益下降25.8%。"),
    ("EPS jumped 25.8%.", "每股收益上升20.8%。"),
    ("EPS jumped 25.8%.", "利润增长25.8%。"),
    ("Revenue jumped 5% while EPS increased 15%.", "营收上升15%，每股收益增长5%。"),
    ("Northstar (EPS) shares rose 15%.", "Northstar（每股收益）的股价上涨15%。"),
])
def test_mutated_claims_remain_ineligible(source, candidate):
    assert translation_errors(source, candidate)


CONDITIONAL_REPORT = (
    "The government launched airstrikes and threatened further action if talks "
    "fail to yield results, potentially extending the conflict."
)
CONDITIONAL_ZH = "政府发动空袭，并威胁称，如果谈判未能取得成果，将采取进一步行动，冲突可能持续。"
CONSENT = "The president will order further action if the parties do not agree to talks."


@pytest.mark.parametrize("source, candidate", [
    (CONDITIONAL_REPORT, CONDITIONAL_ZH),
    (CONSENT, "如果各方不同意谈判，总统将下令采取进一步行动。"),
    ("The board will consider alternatives if negotiations fail to produce an agreement.",
     "如果谈判未能达成协议，董事会将考虑其他方案。"),
    ("The company may cancel the deal if talks fail to yield results.", "如果谈判未能取得成果，公司可能取消交易。"),
    ("The incoming chief executive promised a review.", "即将上任的首席执行官承诺进行审查。"),
    ("Incoming House speaker promises a motion to curtail military force.", "即将上任的众议院议长承诺提出一项限制军事力量的动议。"),
    ("The army launched an attack.", "军方发动了袭击。"),
])
def test_distinguish_conditional_reports_and_role_timing(source, candidate):
    assert not translation_errors(source, candidate)


@pytest.mark.parametrize("source, candidate", [
    (CONDITIONAL_REPORT, CONDITIONAL_ZH.replace("如果", "因为")),
    (CONDITIONAL_REPORT, CONDITIONAL_ZH.replace("未能", "已经")),
    (CONDITIONAL_REPORT, CONDITIONAL_ZH.replace("可能", "已经")),
    (CONDITIONAL_REPORT, CONDITIONAL_ZH.replace("威胁", "证实")),
    (CONDITIONAL_REPORT, CONDITIONAL_ZH.replace("发动", "计划发动")),
    (CONDITIONAL_REPORT, CONDITIONAL_ZH.replace("空袭", "攻击")),
    (CONSENT, "如果各方不参加谈判，总统将下令采取进一步行动。"),
    (CONSENT, "如果各方同意谈判，总统将下令采取进一步行动。"),
    (CONSENT, "如果各方不同意谈判，总统已下令采取进一步行动。"),
    ("The incoming chief executive promised a review.", "已经上任的首席执行官承诺进行审查。"),
    ("The incoming chief executive promised a review.", "即将上任的议长承诺进行审查。"),
    ("The company may cancel the deal if talks fail to yield results.", "如果谈判未能取得成果，公司已取消交易。"),
    ("The company launched a phone.", "公司发动了袭击。"),
])
def test_do_not_move_or_erase_conditions_and_uncertainty(source, candidate):
    assert translation_errors(source, candidate)
