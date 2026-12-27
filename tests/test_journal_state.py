"""新版对照必须来自已接受投递的上一期，预览和试发不推进基准日。"""

import json
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src import main
from src.collectors.stocks import StockSignal
from src.config import HOLDINGS
from src.processors.subject import generator
from src.sender.smtp_sender import DeliveryResult
from src.utils.dates import BEIJING
from src.utils.journal_state import read_previous_issue, save_issue

DAY = date(2026, 12, 24)
NEXT = date(2026, 12, 25)
SCORE = {"score": 58.1, "breakdown": [("VIX", 71, 0.4), ("CNN Fear & Greed", 48.7, 0.45)]}
SIGNALS = [
    StockSignal(HOLDINGS[0], 430, 450, 420, -0.04, 0.02, "DCA"),
    StockSignal(HOLDINGS[1], None, None, None, None, None, "NONE", error="无收盘价"),
]


def test_prior_issue_is_idempotent_and_keeps_missing_data_distinct(tmp_path):
    assert read_previous_issue(tmp_path, NEXT, SCORE) is None
    save_issue(tmp_path, DAY, SIGNALS, SCORE)
    save_issue(tmp_path, DAY, [], None)
    assert read_previous_issue(tmp_path, NEXT, SCORE) == {
        "date": "2026-12-24",
        "score": 58.1,
        "signals": {"MSFT": "DCA", "COST": None},
    }
    changed = {"score": 70.3, "breakdown": [("VIX", 75, 0.4), ("DXY", 65, 0.05)]}
    assert read_previous_issue(tmp_path, NEXT, changed)["score"] is None
    assert read_previous_issue(tmp_path, NEXT, None)["signals"]["MSFT"] == "DCA"


def test_gaps_across_holiday_and_weekend(tmp_path):
    save_issue(tmp_path, NEXT, SIGNALS, SCORE)
    # 25 日刊对应美股 24 日。圣诞和周末休市后应对照上一期。
    assert read_previous_issue(tmp_path, date(2026, 12, 29), SCORE)["date"] == NEXT.isoformat()
    for day in (DAY, NEXT, date(2026, 12, 30), date(2027, 1, 20)):
        assert read_previous_issue(tmp_path, day, SCORE) is None


@pytest.mark.parametrize(
    "update",
    [
        {"version": "v1"},
        {"score": True},
        {"score": float("nan")},
        {"score": 101},
        {"signals": {"MSFT": "unknown"}},
        {"edition": "not-a-day"},
    ],
)
def test_invalid_snapshot_never_supplies_a_comparison(tmp_path, update):
    save_issue(tmp_path, DAY, SIGNALS, SCORE)
    path = tmp_path / "journal_v2.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | update))
    assert read_previous_issue(tmp_path, NEXT, SCORE) is None


def test_corrupt_or_unwritable_cache_is_nonfatal(tmp_path):
    path = tmp_path / "journal_v2.json"
    path.write_bytes(b"\xff")
    assert read_previous_issue(tmp_path, NEXT, SCORE) is None
    save_issue(path, DAY, SIGNALS, SCORE)  # parent path is a file
    assert path.read_bytes() == b"\xff"


@pytest.mark.parametrize("mode", ["classic", "typo", "v2", "preview", "test", "failed", "partial"])
def test_main_journal_switch_and_commit_boundary(tmp_path, monkeypatch, mode):
    v2 = mode not in ("classic", "typo")
    now = datetime(2026, 12, 25, 7, tzinfo=BEIJING)
    monkeypatch.setattr(main, "_STATE_DIR", tmp_path)
    monkeypatch.setenv("BRIEF_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("DELIVERY_RECEIPT_PATH", str(tmp_path / "receipt.json"))
    monkeypatch.setenv("QUALITY_ALERT_PATH", str(tmp_path / "warnings"))
    monkeypatch.setenv("FORCE_SEND", str(mode == "test"))
    monkeypatch.setenv("BRIEF_PREVIEW_ONLY", str(mode == "preview"))
    monkeypatch.setenv("JOURNAL_EDITION", "v2" if v2 else mode)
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
    monkeypatch.setattr(main.stocks, "fetch_all", lambda *a, **kw: SIGNALS)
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
    intro = MagicMock(return_value="原版引言")
    judge = MagicMock(return_value=None)
    monkeypatch.setattr(main.holdings_intro, "write_intro", intro)
    monkeypatch.setattr(main.sentiment_judge, "judge", judge)
    monkeypatch.setattr(main.sentiment_judge, "score_sentiment", lambda _: SCORE)
    render = MagicMock(return_value="<html><body>测试</body></html>")
    monkeypatch.setattr(main, "render_email", render)
    save_issue(tmp_path, DAY, SIGNALS, SCORE)
    path = tmp_path / "journal_v2.json"
    original = path.read_bytes()

    def send(**kwargs):
        assert path.read_bytes() == original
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
    assert intro.called == judge.called == (not v2)
    if v2:
        assert render.call_args.kwargs["journal_v2"] is True
        assert render.call_args.kwargs["previous_issue"]["score"] == 58.1
    else:
        assert "journal_v2" not in render.call_args.kwargs
        assert "previous_issue" not in render.call_args.kwargs
    if mode in ("v2", "partial"):
        assert json.loads(path.read_text())["edition"] == NEXT.isoformat()
    else:
        assert path.read_bytes() == original
