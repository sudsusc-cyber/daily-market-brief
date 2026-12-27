"""新版邮件只在同口径下谈变化，所有重点都有可见文本和文末明细。"""

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from bs4 import BeautifulSoup

from scripts.preview_journal import _sample_signals
from src.collectors.sentiment import SentimentBundle, SentimentMetric
from src.renderer.journal import build_journal
from src.renderer.render import render_email
from src.sender.smtp_sender import _html_to_plain

NOW = datetime(2026, 11, 17, 23, tzinfo=UTC)


def _mail(**kwargs):
    return render_email(
        generated_at=NOW,
        signals=_sample_signals(),
        sentiment=SentimentBundle([SentimentMetric("VIX", 14.3, 15.6, None)], NOW),
        holdings_intro="原版引言",
        company_news_silence_note="昨日无新增报道。",
        **kwargs,
    )


def test_classic_round_trip_and_story_order():
    mood = {"score": 62.5, "argument": "原版说明。"}
    default = _mail(sentiment_verdict=mood)
    previous = {"score": 58.1, "signals": {"NVDA": None, "TSM": None}}
    html = _mail(journal_v2=True, sentiment_verdict=mood, previous_issue=previous)
    assert _mail(journal_v2=False, sentiment_verdict=mood, previous_issue=previous) == default
    assert "原版引言" in default and "原版说明" in default and "journal-v2" not in default
    assert "原版引言" not in html and "原版说明" not in html
    assert html.index("昨日动态") < html.index("持仓明细") < html.index("情绪指标")
    dom = BeautifulSoup(html, "html.parser")
    assert len(dom.select("[data-holding]")) == 13
    assert [r["data-distance"] for r in dom.select("[data-distance]")] == ["NVDA", "TSM", "MSFT"]
    assert "由中性转为偏热" in dom.body.div.text
    assert "数据恢复" in dom.body.div.text and "转入" not in dom.body.div.text
    assert not dom.select("script,canvas,svg")
    plain = _html_to_plain(html)
    assert "较上期升" not in plain
    for key in ("62.5", "58.1", "+4.4 分", "NVDA", "120 周", "250 日", "+3.5%", "昨日无新增报道"):
        assert key in plain
    assert len(html.encode()) < 98304


@pytest.mark.parametrize(
    "score,label",
    [
        (0, "极度恐慌"),
        (25, "偏冷"),
        (40, "中性"),
        (60, "偏热"),
        (75, "极度贪婪"),
        (100, "极度贪婪"),
    ],
)
def test_thermometer_thresholds_and_unchanged(score, label):
    html = _mail(
        journal_v2=True, sentiment_verdict={"score": score}, previous_issue={"score": score}
    )
    soup = BeautifulSoup(html, "html.parser")
    assert float(soup.select_one("[data-journal-score]")["data-journal-score"]) == score
    assert f"上期 {label}" in soup.text and "持平" in soup.text
    assert 'width="0%"' not in html


def test_first_issue_or_no_score_never_implies_movement():
    for mood in (None, {"score": float("nan")}, {"score": 35.2}):
        html = _mail(journal_v2=True, sentiment_verdict=mood)
        assert "data-journal-previous" not in html and "转入" not in html
        assert "情绪指标" in html and "前值" in html
        assert ("data-journal-score" in html) == (mood == {"score": 35.2})


def test_distances_ignore_observation_only_and_keep_a_common_scale():
    by_name = {s.holding.ticker: s for s in _sample_signals()}
    single = replace(by_name["COST"], sma_120=967.00)
    near = by_name["MSFT"]
    normal = build_journal([near, single], None, None)
    assert normal["rows"][0].ticker == "MSFT" and normal["scale"] == 20
    only = build_journal([single], None, None)
    assert only["rows"][0].period == "200 周" and only["scale"] == 40
    detail = build_journal([by_name["TSM"], by_name["NVDA"]], None, None)["rows"]
    assert [(r.ticker, r.period, r.kind) for r in detail] == [
        ("NVDA", "120 周", "大额"),
        ("TSM", "250 日", "定投"),
    ]


def test_missing_never_counted_and_recovery_is_not_entry():
    msft = _sample_signals()[0]
    broken = replace(msft, error="timeout")
    empty = build_journal([broken], None, {"signals": {"MSFT": "DCA"}})
    assert empty["rows"] == [] and empty["summary"] == "MSFT 数据暂缺。"
    leave = build_journal([msft], None, {"signals": {"MSFT": "DCA"}})
    assert "已离开定投区" in leave["summary"]
    touch = replace(msft, last_close=msft.sma_120, signal="DCA")
    entry = build_journal([touch], None, {"signals": {"MSFT": "NONE"}})
    assert "转入定投区" in entry["summary"] and entry["rows"][0].pct == 0
    restored = build_journal([touch], None, {"signals": {"MSFT": None}})
    assert "数据恢复" in restored["summary"] and "转入" not in restored["summary"]
