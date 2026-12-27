"""Check the signal-based foreword and its fallback without making network requests."""

import re
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from scripts.preview_email import _build_mock_signals
from src.collectors.stocks import StockSignal
from src.config import HOLDINGS
from src.processors.august_intro import write_intro
from src.processors.holdings_intro import fallback_intro
from src.renderer.render import render_email
from src.sender.smtp_sender import _html_to_plain

DAY = datetime(2026, 10, 14, 7, tzinfo=UTC)
PROSE = (
    "潮声远近，未必与水深相称。几处价格已回到旧日的刻度，"
    "那些曾在高处叫人心动的生意，到了低处，反倒更考验当初那份判断的分量。"
)


class Client:
    def __init__(self, *answers):
        self.calls = []
        self.answers = iter(answers)

    def chat(self, prompt, **options):
        self.calls.append((prompt, options))
        result = next(self.answers)
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(text=result)


def _signal(ticker, kind, *, price=96.0, weekly=100.0, deep=80.0, daily=None):
    holding = next(h for h in HOLDINGS if h.ticker == ticker)
    return StockSignal(holding, price, weekly, deep, (price-weekly)/weekly,
                       (price-deep)/deep if deep else None, kind, sma_250d=daily)


@pytest.mark.parametrize(("row", "references"), [
    (_signal("MSFT", "DCA"), "120 周（定投 DCA）:-4.0% / 200 周（大额 LUMP_SUM）:+20.0%"),
    (_signal("NVDA", "DCA", weekly=80.0, daily=120.0),
     "250 日（定投 DCA）:-20.0% / 120 周（大额 LUMP_SUM）:+20.0%"),
    (_signal("TSM", "LUMP_SUM", deep=None, daily=120.0),
     "250 日（定投 DCA）:-20.0% / 120 周（大额 LUMP_SUM）:-4.0%"),
    (_signal("COST", "NONE"), "120 周（仅观察，不触发）:-4.0% / 200 周（大额 LUMP_SUM）:+20.0%"),
])
def test_intro_uses_the_original_style_and_signal_details(row, references):
    model = Client(PROSE)
    assert write_intro([row], client=model) == PROSE
    (payload, options), = model.calls
    kind = row.signal
    assert payload.splitlines()[-1] == f"- {row.holding.ticker} | 96.00 | {references} | {kind}"
    assert f"LUMP_SUM={int(kind == 'LUMP_SUM')},DCA={int(kind == 'DCA')},无信号={int(kind == 'NONE')}" in payload
    prompt = options["task_extra"]
    assert "古典文气" in prompt and "哲学韵味" in prompt and "60-110" in prompt
    assert "不要劝告" in prompt and "持仓信号" in prompt
    assert not options.get("task_only") and not options["thinking"]
    assert options["temperature"] == 0.7 and options["max_tokens"] == 800


def test_intro_and_email_compute_both_deviations_before_rounding_the_prices():
    # These inputs straddle a one-decimal rounding boundary after rounding to cents.
    rows = [
        _signal("KO", "NONE", price=94.069, weekly=75.131, deep=69.554)
        if row.holding.ticker == "KO" else row for row in _build_mock_signals()
    ]
    model = Client(PROSE)
    text = write_intro(rows, client=model)
    payload = model.calls[0][0]
    html = render_email(signals=rows, holdings_intro=text, generated_at=DAY)
    table = BeautifulSoup(html, "html.parser")
    assert len(table.select("[data-holding]")) == len(rows)
    for row in rows:
        ticker = row.holding.ticker
        detail, = [line for line in payload.splitlines() if line.startswith(f"- {ticker} | ")]
        slots = table.select(f'[data-holding="{ticker}"] .holding-average-delta .holding-reference-slot')
        assert len(slots) == 2
        assert re.findall(r"[+-]\d+\.\d%", detail) == [slot.get_text(strip=True) for slot in slots]
        assert detail.endswith(" | " + row.signal)


def test_missing_quotes_do_not_pass_provider_diagnostics_to_the_writer():
    row = SimpleNamespace(holding=SimpleNamespace(ticker="ACME"), error="private diagnostic", signal="ERROR")
    model = Client(PROSE)
    assert write_intro([row], client=model) == PROSE
    payload = model.calls[0][0]
    assert "取数失败=1" in payload and "ACME" in payload and row.error not in payload


@pytest.mark.parametrize("missing", [None, float("nan"), 0, float("inf"), -1.0])
def test_observation_is_optional_but_missing_price_or_buy_line_is_not_a_signal(missing):
    rows = [
        replace(_signal("COST", "LUMP_SUM", deep=100.0), sma_120=missing),
        replace(_signal("NVDA", "DCA", weekly=80.0, daily=120.0), sma_250d=missing),
        replace(_signal("MSFT", "DCA"), last_close=missing),
        replace(_signal("KO", "NONE"), sma_200=missing),
    ]
    model = Client(PROSE)
    assert write_intro(rows, client=model) == PROSE
    payload = model.calls[0][0]
    assert "LUMP_SUM=1,DCA=0,无信号=0,取数失败=3" in payload
    assert "120 周（仅观察，不触发）:— / 200 周（大额 LUMP_SUM）:-4.0% | LUMP_SUM" in payload
    for ticker in ("NVDA", "MSFT", "KO"):
        assert f"- {ticker} | 取数失败" in payload


def test_errors_and_contradictory_rows_are_not_counted_as_valid_signals():
    failed = replace(_signal("MSFT", "NONE"), last_close=None, error="private diagnostic")
    model = Client(PROSE)
    rows = [failed, _signal("COST", "DCA"), _signal("MCO", "NONE"), _signal("GOOG", "DCA")]
    assert write_intro(rows, client=model) == PROSE
    payload = model.calls[0][0]
    assert "LUMP_SUM=0,DCA=1,无信号=1,取数失败=2" in payload
    assert failed.error not in payload and "- COST | 取数失败" in payload


@pytest.mark.parametrize("empty", ["", None, "   ", TimeoutError("offline"), 12])
def test_retry_and_keep_the_original_paragraph(empty):
    model = Client(empty, "“" + PROSE + "”")
    assert write_intro(_build_mock_signals(), client=model) == PROSE
    assert len(model.calls) == 2 and model.calls[0] == model.calls[1]


def test_no_data_skips_model():
    model = Client(PROSE)
    assert write_intro([], client=model) is None
    assert not model.calls


@pytest.mark.parametrize("failure", [None, TimeoutError("offline")])
def test_unavailable_model_keeps_the_legacy_signal_based_fallback(failure):
    model = Client(failure, failure, PROSE)
    rows = _build_mock_signals()
    text = write_intro(rows, client=model)
    assert text is None and len(model.calls) == 2
    html = render_email(signals=rows, holdings_intro=text, generated_at=DAY)
    fallback = fallback_intro(rows, DAY)
    assert fallback in BeautifulSoup(html, "html.parser").get_text()
    assert fallback in _html_to_plain(html)


def test_original_spacing_and_punctuation_reach_both_mail_parts():
    line = "眼前的NVDA与旧日的NVDA，价格各异。"
    html = render_email(signals=_build_mock_signals(), holdings_intro=line, generated_at=DAY)
    assert BeautifulSoup(html, "html.parser").get_text().count(line) == 1
    assert _html_to_plain(html).count(line) == 1
