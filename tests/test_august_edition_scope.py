from datetime import UTC, datetime
from types import SimpleNamespace

from bs4 import BeautifulSoup

from scripts.preview_email import _build_mock_signals
from src.config import COMPANY_HOLDINGS, HOLDINGS
from src.processors import august_intro
from src.renderer.render import render_email
from src.valuation.models import ValuationDisplay
from src.valuation.policy import POLICIES


def test_removed_holdings_are_absent_from_runtime_and_preview():
    removed = {'0700.HK', '9992.HK'}
    assert not removed.intersection(h.ticker for h in HOLDINGS)
    assert not removed.intersection(h.ticker for h in COMPANY_HOLDINGS)
    assert not removed.intersection(POLICIES)
    assert {s.holding.ticker for s in _build_mock_signals()} == {h.ticker for h in HOLDINGS}


def test_bottom_modules_are_not_rendered_even_if_data_is_supplied():
    signals = _build_mock_signals()
    html = render_email(signals=signals, generated_at=datetime(2026, 8, 5, tzinfo=UTC),
                        jiangsu_fuel_alert=SimpleNamespace(direction='上涨', detail='测试油价'),
                        buffett_13f=SimpleNamespace(is_new=True),
                        judgment_section=SimpleNamespace(items=[{'thesis': '长期判断测试'}]))
    text = BeautifulSoup(html, 'html.parser').get_text(' ', strip=True)
    for phrase in ['0700.HK', '9992.HK', '腾讯', '泡泡玛特', '油价预告', '长期判断测试', '13F']:
        assert phrase not in text
    for signal in signals:
        assert signal.holding.ticker in text


def test_august_intro_uses_original_style_and_current_signals():
    class Client:
        def chat(self, payload, **kwargs):
            assert '哲学韵味' in kwargs['task_extra']
            assert '0700.HK' not in payload and '9992.HK' not in payload
            return SimpleNamespace(text='时间让投资者看清企业，也让判断沉淀。', error=None)

    assert august_intro.write_intro(_build_mock_signals(), client=Client()).startswith('时间')


def test_fair_value_column_is_omitted_even_if_old_caller_supplies_values():
    html = render_email(signals=_build_mock_signals(), generated_at=datetime(2026, 8, 5, tzinfo=UTC),
                        valuations={'MSFT': ValuationDisplay(ticker='MSFT', status='current',
                                                            intrinsic_value=600, implied_return=.2)})
    text = BeautifulSoup(html, 'html.parser').get_text(' ', strip=True)
    assert '公允价值' not in text and 'IRR' not in text and '600.00' not in text
    assert not BeautifulSoup(html, 'html.parser').select('.holding-valuation')
