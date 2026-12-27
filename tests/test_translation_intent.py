import pytest

from src.processors.translation_guard import translation_errors


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        ("Shares were set to drop.", "股价预计将下跌。"),
        ("Oil prices are set to rise.", "油价料将上涨。"),
        ("Microsoft set to acquire Apple.", "微软准备收购苹果。"),
        ("The central bank is set to cut rates.", "央行准备降息。"),
        ("The government is set to impose sanctions.", "政府准备实施制裁。"),
        ("The tariff rate was set to 8%.", "关税税率定为8%。"),
        ("The bank cut rates.", "银行已降息。"),
    ],
)
def test_news_forecasts_and_observations(source, translation):
    assert not translation_errors(source, translation)


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        ("Shares were set to drop.", "股价已下跌。"),
        ("Shares were set to drop.", "股价预计将上涨。"),
        ("Shares were set to drop and demand may rise.", "股价下跌，需求可能上升。"),
        ("Microsoft set to acquire Apple.", "微软已收购苹果。"),
        ("Microsoft set to acquire Apple.", "苹果准备收购微软。"),
        ("The central bank cut rates.", "央行准备降息。"),
        ("The bank is set to cut rates.", "银行预计已经降息。"),
        ("The tariff rate was set to 8%.", "关税税率预计为8%。"),
        ("The ministry is set to impose sanctions.", "该部门准备取消制裁。"),
    ],
)
def test_forecast_cannot_change_actor_action_or_execution(source, translation):
    assert translation_errors(source, translation)


def test_export_destination_is_not_ownership():
    source = "Officials set to impose export controls on equipment to Japan"
    assert not translation_errors(source, "官员准备对输往日本的设备实施出口管制。")
    assert "export_destination" in translation_errors(source, "官员准备对日本的设备实施出口管制。")
