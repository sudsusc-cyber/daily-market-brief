"""前值只来自已投递的可比刊期，预览和试发不推进基准。"""

import json
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src import main
from src.processors.subject import generator
from src.sender.smtp_sender import DeliveryResult
from src.utils.dates import BEIJING
from src.utils.sentiment_history import previous_score, save_score

DAY = date(2025, 7, 3)
NEXT = date(2025, 7, 4)
PRIOR = {"score": 40.0, "breakdown": [("VIX", 30, 0.5), ("DXY", 50, 0.5)]}
CURRENT = {"score": 55.0, "breakdown": [("DXY", 50, 0.5), ("VIX", 60, 0.5)]}


def test_retains_first_publication_and_requires_adjacent_editions(tmp_path):
    assert previous_score(tmp_path, NEXT, CURRENT) is None
    save_score(tmp_path, DAY, PRIOR)
    save_score(tmp_path, DAY, CURRENT)
    assert previous_score(tmp_path, NEXT, CURRENT) == 40
    assert previous_score(tmp_path, DAY, CURRENT) is None
    assert previous_score(tmp_path, date(2025, 7, 2), CURRENT) is None
    assert previous_score(tmp_path, date(2025, 7, 8), CURRENT) is None
    # 7 月 4 日的北京晨报后遇到美股假期和周末，下一期应为 8 日。
    save_score(tmp_path, NEXT, CURRENT)
    assert previous_score(tmp_path, date(2025, 7, 8), CURRENT) == 55


@pytest.mark.parametrize(
    "update",
    [
        {"score": True},
        {"score": float("nan")},
        {"score": -1},
        {"score": 101},
        {"coverage": {"stale_metrics": 1}},
        {"breakdown": None},
        {"breakdown": [("VIX", 50, 0.5), ("DXY", 50, 0.4)]},
        {"breakdown": [("VIX", 50, 0.5), ("other", 50, 0.5)]},
    ],
)
def test_invalid_or_different_basis(tmp_path, update):
    save_score(tmp_path, DAY, PRIOR)
    assert previous_score(tmp_path, NEXT, CURRENT | update) is None
    assert previous_score(tmp_path, NEXT, None) is None


def test_corrupt_or_unwritable_cache_is_optional(tmp_path):
    path = tmp_path / "sentiment_history.json"
    path.write_bytes(b"\xff")
    assert previous_score(tmp_path, NEXT, CURRENT) is None
    save_score(path, DAY, PRIOR)
    save_score(tmp_path, DAY, PRIOR)
    payload = json.loads(path.read_text())
    assert set(payload) == {"edition", "score", "weights", "levels"}
    assert payload.pop("levels") == {"VIX": 30, "DXY": 50}
    path.write_text(json.dumps(payload))
    assert previous_score(tmp_path, NEXT, CURRENT) == 40
    path.write_text(json.dumps(payload | {"score": False}))
    assert previous_score(tmp_path, NEXT, CURRENT) is None


@pytest.mark.parametrize("mode", ["daily", "preview", "test", "failed", "partial"])
def test_main_advances_after_acceptance_only(tmp_path, monkeypatch, mode):
    now = datetime.combine(NEXT, datetime.min.time(), tzinfo=BEIJING)
    monkeypatch.setattr(main, "_STATE_DIR", tmp_path)
    monkeypatch.setenv("BRIEF_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("DELIVERY_RECEIPT_PATH", str(tmp_path / "receipt.json"))
    monkeypatch.setenv("QUALITY_ALERT_PATH", str(tmp_path / "warnings"))
    monkeypatch.setenv("FORCE_SEND", str(mode == "test"))
    monkeypatch.setenv("BRIEF_PREVIEW_ONLY", str(mode == "preview"))
    monkeypatch.setattr(main, "now_beijing", lambda: now)
    monkeypatch.setattr(main, "already_sent_today", lambda: False)
    settings = SimpleNamespace(
        deepseek_model="mock",
        deepseek_api_key="mock",
        morningstar_fair_value_enabled=False,
        finnhub_api_key="",
        fred_api_key="",
        email_recipient="a@example.com,b@example.com",
        qq_email_address="sender@example.com",
        qq_email_auth_code="mock",
    )
    monkeypatch.setattr(main, "load_settings", lambda: settings)
    llm = MagicMock()
    llm.estimate_cost_cny.return_value = 0
    monkeypatch.setattr(main, "LLMClient", lambda **kw: llm)
    monkeypatch.setattr(main.stocks, "fetch_all", lambda *a, **kw: [])
    for collector in (main.company_news, main.macro_news, main.figures, main.frontier_labs):
        monkeypatch.setattr(collector, "fetch_all", lambda *a, **kw: ([], {}))
    monkeypatch.setattr(
        main.sentiment, "fetch_all", lambda *a, **kw: main.sentiment.SentimentBundle([], now)
    )
    monkeypatch.setattr(
        main.header_image, "pick_header_image", lambda *a: main.header_image._tier3_local()
    )
    monkeypatch.setattr(main, "_load_logo_assets", lambda *a: ({}, []))
    monkeypatch.setattr(generator, "generate_subject", lambda *a, **kw: "测试")
    for processor in (main.news_summarizer, main.macro_filter, main.figure_filter):
        monkeypatch.setattr(processor, "generate_silence_note", lambda *a, **kw: None)
    monkeypatch.setattr(main.holdings_intro, "write_intro", lambda *a, **kw: None)
    monkeypatch.setattr(main.sentiment_judge, "judge", lambda *a, **kw: CURRENT)
    render = MagicMock(return_value="<html><body>测试</body></html>")
    monkeypatch.setattr(main, "render_email", render)
    save_score(tmp_path, DAY, PRIOR)
    path = tmp_path / "sentiment_history.json"
    original = path.read_bytes()

    def send(**kwargs):
        assert path.read_bytes() == original
        assert not (tmp_path / "signal_history.json").exists()
        assert mode != "preview"
        if mode == "failed":
            raise RuntimeError("SMTP failure")
        if mode == "partial":
            return DeliveryResult(("a@example.com",), {"b@example.com": (550, b"refused")})
        return DeliveryResult(tuple(kwargs["recipient"]), {})

    monkeypatch.setattr(main, "send_html_email", send)
    if mode == "failed":
        with pytest.raises(RuntimeError, match="SMTP failure"):
            main.main()
    else:
        assert main.main() == 0
    assert render.call_args.kwargs["previous_sentiment_score"] == 40
    assert (tmp_path / "signal_history.json").exists() == (mode in ("daily", "partial"))
    if mode in ("daily", "partial"):
        assert json.loads(path.read_text())["score"] == 55
    else:
        assert path.read_bytes() == original
