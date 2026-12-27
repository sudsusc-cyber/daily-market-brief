"""Check the signal-based foreword and its fallback without making network requests."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from scripts.preview_email import _build_mock_signals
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


@pytest.mark.parametrize("kind", ["NONE", "DCA", "LUMP_SUM"])
def test_intro_uses_the_original_style_and_signal_details(kind):
    row = SimpleNamespace(holding=SimpleNamespace(ticker="ACME"), last_close=96.0,
                          delta_120=-0.04, delta_200=0.125, signal=kind, error=None)
    model = Client(PROSE)
    assert write_intro([row], client=model) == PROSE
    (payload, options), = model.calls
    assert f"ACME | 96.00 | -4.0% | +12.5% | {kind}" in payload
    assert f"LUMP_SUM={int(kind == 'LUMP_SUM')},DCA={int(kind == 'DCA')},无信号={int(kind == 'NONE')}" in payload
    prompt = options["task_extra"]
    assert "古典文气" in prompt and "哲学韵味" in prompt and "60-110" in prompt
    assert "不要劝告" in prompt and "持仓信号" in prompt
    assert not options.get("task_only") and not options["thinking"]


def test_missing_quotes_do_not_pass_provider_diagnostics_to_the_writer():
    row = SimpleNamespace(holding=SimpleNamespace(ticker="ACME"), error="private diagnostic", signal="ERROR")
    model = Client(PROSE)
    assert write_intro([row], client=model) == PROSE
    payload = model.calls[0][0]
    assert "取数失败=1" in payload and "ACME" in payload and row.error not in payload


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
