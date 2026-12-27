"""Directional forecasts, comparable retail growth, and currency-aware amounts."""
import pytest

from src.processors.translation_guard import translation_errors

OUTLOOK = "COST sees higher capital spending as warehouse growth accelerates"
RETAIL = (
    "According to Mastercard, U.S. retail sales excluding gas and autos increased "
    "4.3% year over year (YOY) from November 1 through December 20."
)
RETAIL_ZH = "据 Mastercard，11 月 1 日至 12 月 20 日，美国剔除汽油和汽车后的零售额同比增长 4.3%。"
BONDS = "Taiwan's TSMC to sell TWD7.4bn in green bonds"


@pytest.mark.parametrize("text", [
    "COST预计资本支出将增加，仓库扩张正在提速",
    "COST 随着仓库扩张提速，资本支出将增加",
    "随着仓库扩张提速，COST 预计将加大资本开支。",
    "随着仓库扩张提速，COST 预计资本开支将更高。",
])
def test_spending_forecast(text):
    assert not translation_errors(OUTLOOK, text)


@pytest.mark.parametrize("text", [
    "COST 的资本支出已增加，仓库扩张加速。",
    "COST 预计资本支出将减少，仓库扩张加速。",
    "COST 预计仓库扩张将加速，资本支出已增加。",
    "COST 预计资本支出，仓库扩张将加速。",
    "COST 预计资本支出不增加，仓库扩张将加速。",
    "COST 预计不增加资本开支，仓库扩张将加速。",
    "META 预计资本支出将增加，仓库扩张加速。",
])
def test_forecast_cannot_borrow_direction_or_modality_from_expansion(text):
    assert translation_errors(OUTLOOK, text)


def test_compare_forecast_and_observation():
    assert not translation_errors("Apple sees lower capital expenditures", "苹果预计资本开支将下降。")
    assert translation_errors("Apple sees lower capital expenditures", "苹果预计资本开支将增加。")
    assert "modality" in translation_errors("Apple sees signs of demand", "苹果预计会有需求迹象。")


def test_year_over_year_retail_sales():
    assert not translation_errors(RETAIL, RETAIL_ZH)
    assert not translation_errors(RETAIL, RETAIL_ZH.replace("零售额同比增长", "零售销售额同比增长（YOY）"))
    assert not translation_errors("Retail sales rose 2% YoY", "零售额同比增长2%。")
    assert not translation_errors("Sales rose 2% year-on-year", "销售额同比增长2%。")
    assert not translation_errors("Retail sales excluding food rose 2% YoY", "不含食品的零售额同比增长2%。")
    assert translation_errors("Retail sales excluding food rose 2% YoY", "不含能源的零售额同比增长2%。")


@pytest.mark.parametrize(("phrase", "wrong"), [
    ("同比", ""), ("同比", "环比"), ("同比", "环比（YOY）"), ("增长", "下降"),
    ("4.3%", "5.9%"), ("4.3%", "4.3 个百分点"), ("20 日", "21 日"),
    ("零售额", "批发销售额"), ("Mastercard", "Visa"),
    ("剔除", "包括"), ("汽油和汽车", "汽车"), ("汽油和汽车", "汽油"),
])
def test_retail_series_cannot_change_scope_period_or_basis(phrase, wrong):
    assert translation_errors(RETAIL, RETAIL_ZH.replace(phrase, wrong))


@pytest.mark.parametrize("text", [
    "台湾的TSMC将出售74亿TWD绿色债券",
    "台湾的 TSMC 将发行 TWD7.4bn 绿色债券",
    "台湾的台积电拟发行 74 亿新台币绿色债券。",
    "台湾的台积电将发行新台币74亿元绿色债券。",
    "台湾的台积电将发售 NT$7.4 billion 绿色债券。",
])
def test_currency_and_scale_equivalence(text):
    assert not translation_errors(BONDS, text)


@pytest.mark.parametrize("amount", [
    "7.4 亿新台币", "740 亿 TWD", "74 亿美元", "74 亿港元", "74 亿人民币", "74 亿",
    "74 亿欧元", "超过 74 亿新台币", "TWD7.4bn 美元", "TWD7.4mn", "TWD7.4%",
])
def test_amount_includes_magnitude_currency_and_bound(amount):
    assert "quantities_or_units" in translation_errors(BONDS, f"台湾的台积电将发行{amount}绿色债券。")


def test_money_is_bound_to_its_own_unit_and_actor():
    assert translation_errors(BONDS, "台湾的台积电已发行 74 亿新台币绿色债券。")
    assert translation_errors(BONDS, "台湾的台积电拟购买 74 亿新台币绿色债券。")
    assert translation_errors(BONDS, "台湾的台积电拟发行 74 亿新台币股票。")
    assert translation_errors(BONDS, "台湾的英伟达将发行 74 亿新台币绿色债券。")
    assert translation_errors(
        "TSMC to sell TWD7.4bn and $2bn in bonds",
        "台积电将发行74亿美元和20亿新台币债券。",
    )


@pytest.mark.parametrize(("identifier", "replacement"), [
    ("YOY", "同比"), ("TWD", "新台币"), ("TWD6", "新台币6"), ("TWD6-Pro", "TWD6-Max"),
])
def test_non_monetary_identifiers_are_literal(identifier, replacement):
    assert any(error.startswith("identifier:") for error in translation_errors(
        f"{identifier} announced new products.", f"{replacement} 宣布了新产品。"
    ))


@pytest.mark.parametrize("movement", ["基本持平", "变动不大", "几无变化", "大致不变"])
def test_little_changed_allows_a_small_unspecified_move(movement):
    source = "10-year yield remains above 5%. U.S. Treasury yields were little changed on Tuesday."
    assert not translation_errors(source, f"10年期收益率仍高于5%，周二美国国债收益率{movement}。")


@pytest.mark.parametrize("movement", ["完全不变", "大幅波动", "小幅上涨", "略有下跌", "基本持平后下跌"])
def test_little_changed_retains_magnitude_and_does_not_invent_direction(movement):
    assert translation_errors("Treasury yields were little changed.", f"美国国债收益率{movement}。")


def test_near_flat_cannot_mask_a_second_move_or_wrong_number():
    source = "Yields were little changed while stocks rose 2%."
    assert not translation_errors(source, "收益率基本持平，股市上涨2%。")
    assert translation_errors(source, "收益率基本持平，股市下跌2%。")
    assert translation_errors(source, "收益率基本持平，股市上涨3%。")
    assert translation_errors("Treasury yields rose.", "美国国债收益率基本持平。")


@pytest.mark.parametrize("agent", ["AI 智能体", "AI智能体"])
@pytest.mark.parametrize("region", ["非美国", "美国以外的", "美国境外的"])
def test_agent_spacing_preserves_excluded_market(agent, region):
    source = "An AI agent company renewed its non-U.S. agreement with Google through 2027."
    text = f"一家{agent}公司与Google续签了{region}协议，期限至2027年。"
    assert not translation_errors(source, text)


@pytest.mark.parametrize("region", ["", "美国", "美国境内", "非英国", "全球"])
def test_non_us_agreement_cannot_change_or_drop_the_exclusion(region):
    source = "An AI agent company renewed its non-US agreement with Google."
    text = f"一家AI智能体公司与Google续签了{region}协议。"
    assert "localized_entity_binding" in translation_errors(source, text)


def test_ai_entity_must_still_be_an_agent():
    source = "An AI agent company renewed its non-U.S. agreement."
    assert "localized_entity_binding" in translation_errors(source, "一家AI模型公司续签了非美国协议。")
