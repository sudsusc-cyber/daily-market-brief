"""端到端 render_email() 测试 — 覆盖空数据 / silence note / 最小输入。

补足 test_render_filters.py 的 gap:filter 单测齐全,但整体渲染路径
(模板分支、降级、空集合处理)缺测试。Round 1 死代码审计指出的盲点。
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from src.collectors.buffett_13f import BuffettBundle, Filing13F
from src.collectors.figures import FigureBundle
from src.collectors.jiangsu_fuel import JiangsuFuelAlert
from src.collectors.stocks import StockSignal
from src.config import HOLDINGS
from src.processors.thesis.renderer import build_judgment_section
from src.renderer.render import (
    _EMAIL_HTML_WARNING_BYTES,
    _build_sentiment_gauge,
    _compact_inline_styles,
    render_email,
)
from src.utils.email_typography import EMAIL_EDITORIAL_SERIF, EMAIL_NUMERIC_FEATURES
from src.valuation.models import ValuationDisplay


def _one_figure_bundle() -> FigureBundle:
    """非空 figures 进入"关键发言"段(模板入口条件)。items 留空模拟 LLM 全砍后场景。"""
    return FigureBundle(person="黄仁勋", query="Jensen Huang", person_en="Jensen Huang", items=[])


def _one_signal() -> StockSignal:
    """最简单的非空 signal — 1 个 holding,无价格(模拟 stocks.fetch_all 全失败)。"""
    return StockSignal(
        holding=HOLDINGS[0],
        last_close=None, sma_120=None, sma_200=None,
        delta_120=None, delta_200=None,
        signal="NONE", error="test_fixture",
    )


def test_inline_style_compaction_preserves_body_and_media_css() -> None:
    raw = (
        '<div style=" color : #7A1F2B ; margin : 0  4px ; ">正文 空格保留</div>'
        '<style>.x { color: red; }</style>'
    )

    compacted = _compact_inline_styles(raw)

    assert 'style="color:#7A1F2B;margin:0  4px"' in compacted
    assert "正文 空格保留" in compacted
    assert "<style>.x { color: red; }</style>" in compacted


def test_render_email_with_minimum_data_does_not_raise() -> None:
    """所有 optional 字段 None — 不抛异常,返回非空 HTML。"""
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
    )
    assert "<html" in html.lower()
    assert len(html.encode("utf-8")) > 1000  # 至少有完整模板骨架


def test_sentiment_prior_observation_header_compensates_trailing_letter_spacing() -> None:
    sentiment = SimpleNamespace(metrics=[
        SimpleNamespace(name="VIX", unit="", stale_from=None, error=None,
                        current=20.0, prior=21.0, delta=-1.0),
    ])
    html = render_email(
        signals=[],
        generated_at=datetime(2026, 8, 28, 7, 0, tzinfo=UTC),
        sentiment=sentiment,
    )
    assert '前&nbsp;</span><span style="letter-spacing:0">值</span>' in html


def test_reference_lines_immediately_precede_signal_even_with_legacy_valuation() -> None:
    signal = StockSignal(
        holding=HOLDINGS[0],
        last_close=100.0,
        sma_120=90.0,
        sma_200=80.0,
        delta_120=0.111,
        delta_200=0.25,
        signal="NONE",
    )
    valuation = ValuationDisplay(
        ticker="MSFT",
        status="current",
        intrinsic_value=120.0,
        implied_return=0.112,
        hurdle_rate=0.10,
        currency_symbol="$",
    )
    html = render_email(
        signals=[signal],
        generated_at=datetime(2026, 8, 28, 7, 0, tzinfo=UTC),
        valuations={"MSFT": valuation},
        valuation_checked_at=datetime(2026, 8, 28, 6, 58, tzinfo=UTC),
    )
    soup = BeautifulSoup(html, "html.parser")
    row = soup.select_one('[data-holding="MSFT"]')
    assert len(row.find_all("td", recursive=False)) == 4
    assert row.select_one(".holding-average + .holding-signal")
    assert soup.select_one(".holding-group-lines").get_text(strip=True) == "120 周/200 周"
    assert '参&nbsp;考&nbsp;<span style="letter-spacing:0">线</span>' in html
    assert "距参考线幅度" in html
    assert "买入线" not in html
    assert soup.select_one(".holding-average-main").get_text(strip=True) == "90.00/80.00"
    assert not row.select(".holding-valuation, .holding-implied-return")
    assert "内在价值" not in soup.get_text() and ">120.00<" not in html and "IRR" not in html


def test_holdings_are_grouped_with_correct_average_values():
    from scripts.preview_email import _build_mock_signals, _build_mock_valuations

    signals = _build_mock_signals()
    html = render_email(signals=signals, generated_at=datetime.now(UTC), valuations=_build_mock_valuations())
    soup = BeautifulSoup(html, "html.parser")
    groups = soup.select("tbody[data-strategy-group]")
    assert [g["data-strategy-group"] for g in groups] == ["us_weekly", "us_daily_weekly", "us_deep"]
    assert [[row["data-holding"] for row in group.select("tr[data-holding]")] for group in groups] == [
        ["MSFT", "GOOG", "AAPL", "BRK.B", "QQQM"], ["NVDA", "TSM"],
        ["COST", "MA", "MCO", "KO", "LIN", "AXP"],
    ]
    assert [g.select_one(".holding-group-lines").get_text(strip=True) for g in groups] == [
        "120 周/200 周", "250 日/120 周", "120 周*/200 周",
    ]
    nvda = soup.select_one('[data-holding="NVDA"]')
    assert nvda.select_one(".holding-average-main").get_text() == "220.40/140.29"
    assert nvda.select_one(".holding-signal").get_text(strip=True) == "DCA"
    tsm = soup.select_one('[data-holding="TSM"]')
    assert tsm.select_one(".holding-signal").get_text(strip=True) == "Lump-sum"
    for ticker in ("MCO", "KO", "LIN"):
        row = soup.select_one(f'[data-holding="{ticker}"]')
        assert len(row.select(".holding-average-main .holding-reference-slot")) == 2
        assert row.select_one(".holding-signal").get_text(strip=True) == "—"
    assert soup.select_one('[data-holding="MCO"] .holding-average-main').get_text() == "502.80/390.50"
    assert len(soup.select(".holding-observation-marker")) == 1
    assert groups[2].select_one(".holding-observation-marker")
    assert "组仅 200 周触发大额" in soup.get_text()
    assert not soup.select(".holding-valuation")
    assert set(_build_mock_valuations()) == {signal.holding.ticker for signal in signals}
    qqqm = soup.select_one('[data-holding="QQQM"]')
    assert qqqm.select_one(".holding-average-main").get_text() == "270.00/230.00"
    assert qqqm.select_one(".holding-signal").get_text(strip=True) == "—"
    assert all(label not in soup.get_text() for label in ("美股 · 双线", "美股 · 日周线", "美股 · 单线", "港股 · 双线"))
    for row in soup.select(".holding-group-heading"):
        assert not row.find("td").get_text(strip=True)
        assert "bgcolor" not in row.attrs
        assert "background-color" not in str(row)
        assert row.select_one(".holding-group-lines")["align"] == "right"
        assert row.find_all("td", recursive=False)[0]["colspan"] == "2"
        assert "border-bottom" not in str(row)
    assert len(html.encode("utf-8")) < _EMAIL_HTML_WARNING_BYTES


def test_strategy_groups_without_valuations_have_consistent_colspans():
    from scripts.preview_email import _build_mock_signals

    soup = BeautifulSoup(render_email(signals=_build_mock_signals(), generated_at=datetime.now(UTC)), "html.parser")
    for row in soup.select(".holding-group-heading"):
        assert sum(int(td.get("colspan", 1)) for td in row.find_all("td", recursive=False)) == 4


def test_reference_numbers_and_period_labels_have_compact_slash_spacing():
    from scripts.preview_email import _build_mock_signals, _build_mock_valuations

    for valuations in (None, _build_mock_valuations()):
        soup = BeautifulSoup(render_email(signals=_build_mock_signals(), generated_at=datetime.now(UTC), valuations=valuations), "html.parser")
        for group in soup.select("[data-strategy-group]"):
            heading = group.select_one(".holding-group-lines")
            assert "padding:6px 0 0 16px" in heading["style"]
            assert "line-height:14px" in heading["style"]
            slot_count = 2
            assert len(heading.select(".holding-period-label")) == slot_count
            assert not heading.select(".holding-reference-slot,.holding-reference-divider")
            assert "width:" not in str(heading)
            assert len(heading.select(".holding-period-divider")) == slot_count - 1
            assert all("padding:0 3px" in divider["style"] for divider in heading.select(".holding-period-divider"))
            for block in group.select(".holding-average-main,.holding-average-delta"):
                slots = block.select(".holding-reference-slot")
                assert len(slots) == slot_count
                assert "width:" not in str(block)
                assert all("style" not in slot.attrs for slot in slots)
                dividers = block.select(".holding-reference-divider")
                assert len(dividers) == slot_count - 1
                assert all("padding:0 2px" in divider["style"] for divider in dividers)


def test_strategy_group_rules_are_continuous_with_and_without_valuations():
    from scripts.preview_email import _build_mock_signals, _build_mock_valuations

    for valuations in (None, _build_mock_valuations()):
        signals = _build_mock_signals()
        # 错误态跨列也必须保留整条组间线，不能在右边断开。
        next(s for s in signals if s.holding.ticker == "TSM").error = "fixture unavailable"
        soup = BeautifulSoup(render_email(signals=signals, generated_at=datetime.now(UTC), valuations=valuations), "html.parser")
        rules = soup.select(".holding-group-end")
        assert [row["data-holding"] for row in rules] == ["QQQM", "TSM"]
        for row in rules:
            cells = row.find_all("td", recursive=False)
            assert sum(int(td.get("colspan", 1)) for td in cells) == 4
            assert all("border-bottom:1px solid #6f685c" in td["style"].lower() for td in cells)
        for row in soup.select("tr[data-holding]:not(.holding-group-end)"):
            assert all("border-bottom:1px solid #d9d2be" in td["style"].lower() for td in row.find_all("td", recursive=False))


def test_old_morningstar_input_cannot_change_the_daily_table() -> None:
    signal = StockSignal(
        holding=HOLDINGS[0],
        last_close=400.0,
        sma_120=380.0,
        sma_200=320.0,
        delta_120=0.053,
        delta_200=0.25,
        signal="NONE",
    )
    valuation = ValuationDisplay(
        ticker="MSFT",
        status="current",
        intrinsic_value=600.0,
        implied_return=0.50,
        hurdle_rate=0.10,
        value_label="公允价值",
        return_label="IRR",
    )
    html = render_email(
        signals=[signal],
        generated_at=datetime(2026, 8, 28, 7, 0, tzinfo=UTC),
        valuations={"MSFT": valuation},
    )
    assert html == render_email(signals=[signal], generated_at=datetime(2026, 8, 28, 7, 0, tzinfo=UTC))
    assert valuation.intrinsic_value == 600 and valuation.implied_return == .5


def test_holdings_table_pending_never_backfills_approximate_value() -> None:
    signal = StockSignal(
        holding=HOLDINGS[0],
        last_close=100.0,
        sma_120=90.0,
        sma_200=80.0,
        delta_120=0.111,
        delta_200=0.25,
        signal="NONE",
    )
    valuation = ValuationDisplay(
        ticker="MSFT",
        status="new_filing_pending",
        hurdle_rate=0.10,
        currency_symbol="$",
    )
    html = render_email(
        signals=[signal],
        generated_at=datetime(2026, 8, 28, 7, 0, tzinfo=UTC),
        valuations={"MSFT": valuation},
    )
    assert valuation.is_pending and valuation.intrinsic_value is None
    soup = BeautifulSoup(html, "html.parser")
    assert not soup.select(".holding-valuation, .holding-valuation-pending")
    assert "公允价值" not in soup.get_text()
    assert "安全边际" not in html


def test_historical_reference_remains_separate_from_live_prices():
    from scripts.preview_email import _build_mock_signals

    signal = _build_mock_signals()[0]
    valuation = ValuationDisplay(ticker=signal.holding.ticker, status="not_due",
        intrinsic_value=600, implied_return=0.125, hurdle_rate=0.1,
        value_label="公允价值", historical_reference=True,
        data_note="MSFT 沿用上次核验值")
    html = render_email(signals=[signal], generated_at=datetime(2026, 9, 4, tzinfo=UTC),
                        valuations={signal.holding.ticker: valuation})
    soup = BeautifulSoup(html, "html.parser")
    assert valuation.historical_reference and valuation.intrinsic_value == 600
    assert valuation.implied_return == .125 and valuation.data_note == "MSFT 沿用上次核验值"
    assert not soup.select(".holding-valuation, .holding-implied-return")
    assert valuation.data_note not in soup.get_text() and "600.00" not in soup.get_text()
    assert soup.select_one('[data-holding="MSFT"] .holding-average-main').get_text() == "410.50/360.20"


def test_missing_etf_fair_value_has_no_placeholder_in_numeric_column():
    from scripts.preview_email import _build_mock_signals, _build_mock_valuations

    signals = _build_mock_signals()
    valuations = _build_mock_valuations()
    valuations.pop("QQQM")
    html = render_email(signals=signals, generated_at=datetime(2026, 9, 4, tzinfo=UTC),
                        valuations=valuations)
    soup = BeautifulSoup(html, "html.parser")
    etf = soup.select_one('[data-holding="QQQM"]')
    assert etf.select_one(".holding-average-main").get_text(strip=True) == "270.00/230.00"
    assert not etf.select(".holding-valuation") and "公允价值未核验" not in soup.get_text()


def test_render_email_uses_one_editorial_number_system_everywhere() -> None:
    """全邮件统一齐高数字骨架，并启用等宽数字。"""
    signal = StockSignal(
        holding=HOLDINGS[0],
        last_close=1234.56,
        sma_120=1100.0,
        sma_200=900.0,
        delta_120=0.1223,
        delta_200=0.3717,
        signal="NONE",
    )
    html = render_email(
        signals=[signal],
        generated_at=datetime(2026, 8, 17, 7, 0, tzinfo=UTC),
        jiangsu_fuel_alert=_mock_jiangsu_fuel(),
    )

    assert f"font-family:{EMAIL_EDITORIAL_SERIF}" in html
    assert EMAIL_NUMERIC_FEATURES.rstrip(";") in html
    assert EMAIL_EDITORIAL_SERIF.startswith("Cambria,'Times New Roman'")
    assert not EMAIL_EDITORIAL_SERIF.startswith("Georgia")
    assert "font-family:Charter,Georgia" not in html
    assert "font-family:'Noto Serif SC','Songti SC','SimSun',Georgia" not in html
    assert "letter-spacing:0" in html  # 数值本身不再被额外拉开字距
    assert "1,234.56" in html


def test_render_email_with_silence_note_renders_it() -> None:
    """figure_summaries 全空时,figure_silence_note 应出现在 HTML 里(章节占位)。

    模板的"关键发言"段进入条件是 figures 非空(原始数据存在),所以测试也要传 figures。
    """
    note = "今夜星河无言"
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        figures=[_one_figure_bundle()],
        figure_summaries=[],
        figure_silence_note=note,
    )
    assert note in html


def test_render_email_no_silence_note_uses_template_fallback() -> None:
    """figure_summaries 全空且 figure_silence_note=None → 模板兜底 '群贤皆默,市自为声'。"""
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        figures=[_one_figure_bundle()],
        figure_summaries=[],
        figure_silence_note=None,
    )
    # 模板里写死的兜底字符串(email.html.j2 figure_silence_note or "...")
    assert "群贤皆默" in html


def test_macro_quality_fallback_never_renders_raw_rss_titles() -> None:
    """宏观加工失败时只展示受控占位语，不恢复早期原始列表。"""
    raw_title = "Opinion | Can the U.S. Treasury Save the Yen?"
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        macro_news=[SimpleNamespace(
            source="WSJ",
            error=None,
            items=[SimpleNamespace(
                title=raw_title,
                url="https://example.com/raw",
                published_at=datetime.now(UTC),
            )],
        )],
        macro_news_summary=None,
        macro_news_fallback_note="宏观信息整理未完成，本期从略。",
    )

    assert "宏观视野" in html
    assert "宏观信息整理未完成" in html
    assert raw_title not in html
    assert ">WSJ<" not in html


def test_company_quality_fallback_never_renders_raw_news_titles() -> None:
    """个股摘要失败时只展示受控占位语，不恢复逐公司原始列表。"""
    raw_title = "Microsoft announces an unfiltered raw update"
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        company_news=[SimpleNamespace(
            holding=HOLDINGS[0],
            error=None,
            items=[SimpleNamespace(
                title=raw_title,
                url="https://example.com/raw",
                published_at=datetime.now(UTC),
                source="Reuters",
            )],
        )],
        company_news_summary=None,
        company_news_fallback_note="个股动态整理未完成，本期从略。",
    )

    assert "昨日动态" in html
    assert "个股动态整理未完成" in html
    assert raw_title not in html


def test_figure_processing_failure_wins_over_silence_copy() -> None:
    """人物加工失败不能再伪装成“群贤皆默”。"""
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        figures=[_one_figure_bundle()],
        figure_summaries=[],
        figure_silence_note="群贤皆默，市自为声。",
        figure_fallback_note="关键发言整理未完成，本期从略。",
    )

    assert "关键发言整理未完成" in html
    assert "群贤皆默" not in html


def test_frontier_processing_failure_is_visible() -> None:
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        frontier_labs_items=[],
        frontier_labs_fallback_note="前沿动态整理未完成，本期从略。",
    )

    assert "前沿动态整理未完成" in html


def test_render_email_decorative_logo_has_empty_alt() -> None:
    """相邻已有 ticker 文本，装饰性 logo 使用空 alt 避免屏幕阅读器重复朗读。"""
    s = _one_signal()
    html = render_email(
        signals=[s],
        generated_at=datetime.now(UTC),
        logo_cids={s.holding.ticker: "test_cid"},
    )
    assert 'alt=""' in html


def test_render_email_header_keeps_full_two_to_one_frame() -> None:
    """刊头图保持完整 2:1 内容，并与固定桌面画布等宽。"""
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        header_image_url="cid:header_image",
    )
    assert '<img src="cid:header_image"\n                 width="640"' in html
    assert 'height="320"' not in html
    assert 'height="200"' not in html
    assert "width:640px;min-width:640px;max-width:640px;height:auto" in html


def test_render_email_mobile_uses_scaled_desktop_canvas() -> None:
    """移动端必须缩放同一张桌面画布，不得启用窄屏重排。"""
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
    )

    assert '<meta name="viewport" content="width=672" />' in html
    assert 'class="email-shell"' in html
    assert 'class="email-container" data-email-layout="fixed-desktop" role="presentation" width="640"' in html
    assert "width:640px;min-width:640px;max-width:640px" in html
    assert 'class="email-container" role="presentation" width="100%"' not in html
    assert 'class="holdings-table" width="100%"' in html
    assert "width:100%;max-width:590px;table-layout:fixed" in html
    assert '<table width="590"' not in html
    assert "@media only screen" not in html
    assert ".email-shell {" not in html
    assert '.holding-name { display:block !important;' not in html
    assert ".holding-name { display:none" not in html


def test_render_email_dynamic_source_links_wrap_inside_desktop_canvas() -> None:
    """动态来源名再长也应在固定桌面画布内换行。"""
    long_source = "ExtremelyLongUnbrokenDynamicSourceName" * 8
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        company_news=[SimpleNamespace()],  # 进入昨日动态区块
        company_news_summary=SimpleNamespace(
            summary_html="<div>摘要</div>",
            footnotes=[SimpleNamespace(index=1, url="https://example.com", source=long_source)],
        ),
    )

    assert long_source in html
    assert 'class="source-link"' in html
    assert "white-space:normal;overflow-wrap:anywhere;word-break:break-word" in html
    assert ".source-link {" not in html
    assert f"white-space:nowrap;\">[1] {long_source}" not in html


def test_render_email_no_logo_falls_back_to_text_box() -> None:
    """logo_cids 不含该 ticker 时,渲染 ticker 前 3 字符的文本块兜底。"""
    s = _one_signal()
    html = render_email(
        signals=[s],
        generated_at=datetime.now(UTC),
        logo_cids={},  # 不传 logo
    )
    assert s.holding.ticker[:3] in html


def test_render_email_renders_daily_sentiment_gauge() -> None:
    """综合情绪有 score 时，渲染每天随分数变化的邮件原生仪表。"""
    sentiment = SimpleNamespace(metrics=[SimpleNamespace(
        name="CNN Fear & Greed", unit="", stale_from=None, error=None,
        current=67.5, prior=64.0, delta=3.5,
    )])
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        sentiment=sentiment,
        sentiment_verdict={
            "verdict": "今日情绪 · 偏热",
            "argument": "风险偏好有所回升。第二句不应显示。",
            "score": 67.5,
            "coverage": {
                "valid_metrics": 5,
                "total_metrics": 5,
                "stale_metrics": 1,
            },
        },
    )

    assert 'data-sentiment-gauge="true"' in html
    assert ">67.5<" in html
    assert "风险偏好有所回升。" in html
    assert "第二句不应显示" not in html
    assert "今日情绪" not in html
    assert "background-color:#A96D4F" in html
    assert "background-color:#D97757" not in html
    assert "color:#FFFFFF" in html
    assert 'data-sentiment-score-track="true"' in html
    assert 'data-sentiment-coordinate-frame="true"' in html
    assert 'data-sentiment-label-coordinate-frame="true"' in html
    assert "padding:0 2px" in html
    assert 'data-sentiment-score-position="67.5"' in html
    assert 'data-sentiment-tail-position="67.5"' in html
    assert 'data-sentiment-pointer-position="67.5"' in html
    assert 'data-sentiment-pointer-glyph="true"' in html
    assert "width:57.5%" in html  # 20% 气泡容器以 67.5% 为中心
    assert "width:65.0%" in html  # 5% 箭头容器以 67.5% 为中心
    assert 'data-sentiment-score-bubble="true"' in html
    assert 'data-sentiment-score-face="continuous-corner"' in html
    assert "-webkit-border-radius:12px;border-radius:12px" in html
    assert 'data-sentiment-score-tail-track="true"' in html
    assert 'data-sentiment-pointer-axis="true"' in html
    assert 'display:inline-block;vertical-align:bottom' in html
    assert 'data-sentiment-score-tail="true"' in html
    assert "&#9660;" in html
    assert "color:#A96D4F" in html
    assert "height:8px;text-align:center;font-size:14px" in html
    assert 'data-sentiment-tail-position="67.5" data-sentiment-pointer-position="67.5"' in html
    assert html.count('data-sentiment-pointer-axis="true"') == 1
    assert 'data-sentiment-label="true"' not in html
    assert "极度恐慌" in html
    assert "极度贪婪" in html
    assert 'data-sentiment-glass-tube="true"' in html
    assert 'class="sentiment-glass-tube"' in html
    assert 'data-sentiment-glass-style="quiet-capsule"' in html
    assert 'data-sentiment-glass-tip="curved-clear"' in html
    assert 'data-sentiment-glass-rim="true"' in html
    assert 'data-sentiment-color-bar="true"' in html
    assert html.count('data-sentiment-glass-cell="true"') == 20
    assert "background-image:radial-gradient" not in html
    assert "border:1px solid #C8C1B5" in html
    assert "border-radius:999px" in html
    assert ".sentiment-glass-tube { border-radius:999px 0 0 999px !important; }" in html
    assert "width:100%;max-width:100%;table-layout:fixed" in html
    assert "clip-path:polygon(0 0,calc(100% - 12px) 0,calc(100% - 6px) 12%" in html
    assert "padding:1px;line-height:0;font-size:0;border-radius:999px" in html
    assert "background-color:rgba(248,245,238,0.42)" in html
    assert "0 2px 8px rgba(26,26,26,0.10)" in html
    assert "background-color:#4F6870" in html  # 渐变不支持时仍保留纯色色带
    assert "数据覆盖" not in html
    assert "项沿用缓存" not in html
    assert html.count("▼") == 1


def _mood_email(score, previous=None):
    metric = SimpleNamespace(
        name="VIX", unit="", stale_from=None, error=None, current=18.0, prior=17.0, delta=1.0
    )
    return render_email(
        signals=[_one_signal()],
        generated_at=datetime(2025, 8, 5, tzinfo=UTC),
        sentiment=SimpleNamespace(metrics=[metric]),
        sentiment_verdict={"score": score, "argument": "波动放缓。"},
        previous_sentiment_score=previous,
    )


@pytest.mark.parametrize("score,previous", [(62.5, 58.1), (52.6, 51.4), (38.9, 58.1), (49, 50.2)])
def test_previous_marker_preserves_pointer_and_matches_previous_score(score, previous):
    doc = BeautifulSoup(_mood_email(score, previous), "html.parser")
    axis = doc.select_one("[data-sentiment-pointer-axis]")
    assert axis.select_one("[rowspan]").get_text(" ", strip=True) == f"前值 {previous}"
    side = "right" if previous < score else "left"
    line = axis.select_one(f'td[style*="border-{side}:1px solid"]')
    assert line is not None and line["height"] == "9"
    assert axis.select_one('td[width="17"]') is not None
    cells = axis.tr.find_all("td", recursive=False)
    widths = [float(cell["width"].rstrip("%")) for cell in cells]
    assert sum(widths) == pytest.approx(100)
    pointer = cells.index(axis.select_one("[data-sentiment-pointer-position]"))
    assert sum(widths[:pointer]) + widths[pointer] / 2 == pytest.approx(score)
    assert (widths[0] if previous < score else 100 - widths[-1]) == pytest.approx(previous)
    # 抽去指针行后，色带、气泡、指标表和其余栏目必须与原版相同。
    baseline = BeautifulSoup(_mood_email(score), "html.parser")
    axis.decompose()
    baseline.select_one("[data-sentiment-pointer-axis]").decompose()
    assert doc == baseline


@pytest.mark.parametrize(
    "score,previous,anchor,edge,raised",
    [
        (0, 0, 2.5, "left", True),
        (100, 100, 97.5, "right", True),
        (50, 50, 50, "right", True),
        (46, 46.1, 46.1, "left", True),
        (46, 45.9, 45.9, "right", True),
        (18, 0, 0, "left", True),
        (95, 100, 100, "right", True),
        (0, 3, 3, "left", True),
        (100, 96, 96, "right", True),
        (0, 5, 5, "left", False),
        (100, 95, 95, "right", False),
        (50, 0, 0, "left", False),
        (50, 100, 100, "right", False),
        (20.5, 0, 0, "left", False),
        (79.5, 100, 100, "right", False),
    ],
)
def test_previous_leader_at_overlap_and_edges(score, previous, anchor, edge, raised):
    doc = BeautifulSoup(_mood_email(score, previous), "html.parser")
    axis = doc.select_one("[data-sentiment-pointer-axis]")
    assert axis.select_one("[rowspan]").get_text(" ", strip=True) == f"前值 {previous}"
    lines = axis.select('td[style*="border-top:1px solid #9B8D74"]')
    assert len(lines) == 1
    assert f"border-{edge}:1px solid #9B8D74" in lines[0]["style"]
    assert (lines[0].find_parent(attrs={"data-sentiment-pointer-gap": True}) is not None) == raised

    # 从实际表格列宽反推折线落点，文字换边不能把前值移到别的分数。
    marker = lines[0].find_parent("table").parent
    cells = marker.parent.find_all("td", recursive=False)
    widths = [float(cell["width"].rstrip("%")) for cell in cells]
    assert sum(widths) == pytest.approx(100)
    assert min(widths) > 0
    end = cells.index(marker) + (edge == "right")
    assert sum(widths[:end]) == pytest.approx(anchor)
    assert len(axis.select("[data-sentiment-pointer-glyph]")) == 1
    if raised:
        rows = axis.find_all("tr", recursive=False)
        assert len(rows) == 3
        top = rows[0].find_all("td", recursive=False)
        bottom = rows[2].find_all("td", recursive=False)
        assert len(top) == len(bottom) == int(rows[1].td["colspan"])
        assert top.index(axis.select_one("[data-sentiment-score-tail]").parent) == bottom.index(
            axis.select_one("[data-sentiment-pointer-glyph]").parent
        )


def test_invalid_previous_score_preserves_original_html():
    html = _mood_email(54)
    assert "前值" not in html
    for invalid in (float("nan"), float("inf"), True, -1, 101):
        assert _mood_email(54, invalid) == html
    assert _mood_email(None, 50) == _mood_email(None)


def test_render_email_omits_gauge_when_score_is_missing() -> None:
    """LLM 结论仍可显示；旧数据没有 score 时不渲染空仪表。"""
    sentiment = SimpleNamespace(metrics=[SimpleNamespace(
        name="VIX", unit="", stale_from=None, error=None,
        current=18.0, prior=17.0, delta=1.0,
    )])
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        sentiment=sentiment,
        sentiment_verdict={"verdict": "今日情绪 · 中性", "argument": "方向仍待确认。"},
    )

    assert "今日情绪" not in html
    assert 'data-sentiment-gauge="true"' not in html


def test_sentiment_gauge_badge_color_follows_current_heat_band() -> None:
    """分数始终为白字，徽章底色由当天 0-100 分数所在色带决定。"""
    cases = [
        (10.0, "极度恐慌", "#4F6870"),
        (30.0, "偏冷", "#7C8E91"),
        (50.0, "中性", "#B8AD94"),
        (67.5, "偏热", "#A96D4F"),
        (90.0, "极度贪婪", "#7A1F2B"),
    ]
    for score, label, expected_color in cases:
        gauge = _build_sentiment_gauge({"score": score, "verdict": f"今日情绪 · {label}"})
        assert gauge is not None
        assert gauge["label"] == label
        assert gauge["active_color"] == expected_color

    neutral = _build_sentiment_gauge({"score": 50.0, "verdict": "今日情绪 · 中性"})
    assert neutral is not None
    assert neutral["pointer_percent"] == "50"
    assert neutral["pointer_layout"] == {
        "left_width": 47.5,
        "region_width": 5.0,
        "right_width": 47.5,
        "align": "center",
    }
    assert neutral["bubble_layout"] == {
        "left_width": 40.0,
        "region_width": 20.0,
        "right_width": 40.0,
        "align": "center",
    }
    extreme_fear = _build_sentiment_gauge({"score": 0.0, "verdict": "极度恐慌"})
    extreme_greed = _build_sentiment_gauge({"score": 100.0, "verdict": "极度贪婪"})
    assert extreme_fear is not None
    assert extreme_greed is not None
    assert extreme_fear["bubble_layout"]["left_width"] == 0.0
    assert extreme_fear["bubble_layout"]["align"] == "left"
    assert extreme_fear["pointer_layout"]["left_width"] == 0.0
    assert extreme_fear["pointer_layout"]["align"] == "left"
    assert extreme_greed["bubble_layout"]["right_width"] == 0.0
    assert extreme_greed["bubble_layout"]["align"] == "right"
    assert extreme_greed["pointer_layout"]["right_width"] == 0.0
    assert extreme_greed["pointer_layout"]["align"] == "right"


def test_sentiment_gauge_number_and_arrows_share_exact_percent_coordinate() -> None:
    """非边缘分数下,气泡与箭头容器的几何中心必须等于 score%。"""
    for score in (25.0, 37.5, 50.0, 67.5, 75.0):
        gauge = _build_sentiment_gauge({"score": score, "verdict": "ignored"})
        assert gauge is not None
        pointer = gauge["pointer_layout"]
        bubble = gauge["bubble_layout"]
        assert pointer["left_width"] + pointer["region_width"] / 2 == score
        assert bubble["left_width"] + bubble["region_width"] / 2 == score


def test_sentiment_gauge_uses_judge_thresholds_at_boundaries() -> None:
    """颜色边界必须与 sentiment_judge 的 25/40/60/75 档位完全一致。"""
    cases = [
        (20.0, "极度恐慌", "#4F6870"),
        (24.9, "极度恐慌", "#4F6870"),
        (25.0, "偏冷", "#7C8E91"),
        (39.9, "偏冷", "#7C8E91"),
        (40.0, "中性", "#B8AD94"),
        (59.9, "中性", "#B8AD94"),
        (60.0, "偏热", "#A96D4F"),
        (74.9, "偏热", "#A96D4F"),
        (75.0, "极度贪婪", "#7A1F2B"),
        (79.9, "极度贪婪", "#7A1F2B"),
    ]
    for score, label, color in cases:
        gauge = _build_sentiment_gauge({"score": score, "verdict": label})
        assert gauge is not None
        assert gauge["active_color"] == color

    gauge = _build_sentiment_gauge({"score": 50.0, "verdict": "中性"})
    assert gauge is not None
    assert [segment["width"] for segment in gauge["segments"]] == [25, 15, 20, 15, 25]


def test_sentiment_gauge_label_is_derived_from_score() -> None:
    """即使上游旧 label 漂移，文字与徽章颜色也必须由同一分数档位决定。"""
    gauge = _build_sentiment_gauge({"score": 67.5, "verdict": "今日情绪 · 中性"})

    assert gauge is not None
    assert gauge["label"] == "偏热"
    assert gauge["active_color"] == "#A96D4F"


# ─── 13F 区块重定位测试 ──────────────────────────────────────────────

def _mock_judgment_source(on=None):
    from types import SimpleNamespace
    on = on or datetime.now(UTC).date()
    text = "微软计划投资100亿美元建设云基础设施。"
    url = "https://example.com/verified-thesis"
    row = dict(original_title=text, original_summary="", excerpt=text, output_text=text,
               validated_text=text, mode="source_extract", url=url,
               published_at=on.isoformat(), source_name="Reuters")
    return SimpleNamespace(summary_html=text, evidence=[row],
                           footnotes=[SimpleNamespace(index=1, url=url, source="Reuters")])


def _mock_13f_new() -> BuffettBundle:
    return BuffettBundle(
        latest=Filing13F(
            accession_no="0001067983-26-000005",
            filed_at=datetime(2026, 5, 1, 14, 0, tzinfo=UTC),
            title="13F-HR",
        ),
        is_new=True,
        days_since_filed=3,
    )


def _mock_13f_old() -> BuffettBundle:
    return BuffettBundle(
        latest=Filing13F(
            accession_no="0001067983-26-000005",
            filed_at=datetime(2026, 5, 1, 14, 0, tzinfo=UTC),
            title="13F-HR",
        ),
        is_new=False,
        days_since_filed=3,
    )


@pytest.mark.parametrize("judgment,filing,fuel", [
    (True, False, False),
    (True, True, False),
    (False, True, False),
    (False, False, True),
    (True, True, True),
])
def test_retired_bottom_sections_leave_the_entire_daily_email_unchanged(judgment, filing, fuel):
    # Compare the entire body, including source links, whitespace and section separators.
    now = datetime(2026, 8, 12, tzinfo=UTC)
    kwargs = dict(signals=[_one_signal()], generated_at=now,
                  company_news_summary=_mock_judgment_source(now.date()) if judgment else None)
    expected = render_email(**kwargs)
    if judgment:
        assert "微软计划投资" in expected and "https://example.com/verified-thesis" in expected
    html = render_email(
        **kwargs,
        judgment_section=build_judgment_section(
            sources={"company_news": [kwargs["company_news_summary"]]}, today=now.date()
        ) if judgment else None,
        buffett_13f=_mock_13f_new() if filing else None,
        jiangsu_fuel_alert=_mock_jiangsu_fuel() if fuel else None,
    )
    assert html == expected
    assert "❀" not in html and "data-judgment-marker" not in html
    assert "油价预告" not in html and "伯克希尔最新 13F" not in html


def test_template_omits_section_when_both_empty() -> None:
    """judgment None,13F.is_new=False → 整个 tr 跳过,不含 ❀。"""
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        buffett_13f=_mock_13f_old(),
    )
    assert "❀" not in html
    assert "伯克希尔最新 13F" not in html


def test_template_13f_no_longer_in_figures_section() -> None:
    """旧位置:13F 不再出现在'关键发言'章节。"""
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        figures=[_one_figure_bundle()],
        buffett_13f=_mock_13f_new(),
    )
    # 关键发言章节的 section header 应有
    assert "关键发言" in html
    # 但 Berkshire 13F 小标题不应在 figures 区域内出现
    assert "Berkshire 13F" not in html
    # 系统通知文案也被移除
    assert "SEC EDGAR 检测到" not in html


# ─── 江苏油价预告测试 ──────────────────────────────────────────────


def _mock_jiangsu_fuel() -> JiangsuFuelAlert:
    return JiangsuFuelAlert(
        adjustment_date=datetime(2026, 8, 14, tzinfo=UTC).date(),
        days_until=2,
        direction="下调",
        detail="92 号约 -0.18 元/升；95 号约 -0.2 元/升",
        forecast_source="第一财经",
        forecast_url="https://example.com/fuel-forecast",
        forecast_title="8月14日油价预计下调",
    )


def test_template_does_not_render_fuel_forecast_metadata() -> None:
    alert = JiangsuFuelAlert(
        adjustment_date=datetime(2026, 8, 14, tzinfo=UTC).date(),
        days_until=1,
        direction="下调",
        detail="预计下调<script>alert(1)</script>",
        forecast_source="媒体<script>",
        forecast_url="javascript:alert(1)",
        forecast_title='标题\" onmouseover=\"alert(1)',
    )
    html = render_email(
        signals=[_one_signal()],
        generated_at=datetime.now(UTC),
        jiangsu_fuel_alert=alert,
    )

    assert "<script>alert(1)</script>" not in html
    assert "alert(1)" not in html
    assert "媒体&lt;script&gt;" not in html
    assert "javascript:alert(1)" not in html
    assert "onmouseover=\"alert(1)" not in html


@pytest.mark.parametrize("warning_threshold", [1, 98_304, 10_000_000])
def test_full_editorial_email_preserves_sources_above_size_warning(
    caplog, monkeypatch, warning_threshold,
) -> None:
    """超过旧预算也完整保留四个板块的来源、链接及 inline 样式。"""
    monkeypatch.setattr("src.renderer.render._EMAIL_HTML_WARNING_BYTES", warning_threshold)
    signals = [
        StockSignal(
            holding=holding,
            last_close=100.0 + index,
            sma_120=95.0 + index,
            sma_200=85.0 + index,
            delta_120=0.0526,
            delta_200=0.1765,
            signal=("DCA" if index % 5 == 0 else "NONE"),
        )
        for index, holding in enumerate(HOLDINGS)
    ]
    sentiment = SimpleNamespace(metrics=[
        SimpleNamespace(
            name=name,
            unit=unit,
            stale_from=None,
            error=None,
            current=current,
            prior=current - 1.0,
            delta=1.0,
        )
        for name, unit, current in (
            ("CNN Fear & Greed", "", 68.0),
            ("VIX", "", 18.5),
            ("DXY", "", 99.2),
            ("Shiller PE", "", 36.4),
            ("高收益债利差", "bp", 288.0),
        )
    ])

    def long_url(section: str, index: int) -> str:
        return (
            f"https://example.com/{section}/{index}/"
            + "source-archive-and-verification-path-" * 3
        )

    row_style = (
        "margin:0 0 10px 0;padding:0;"
        f"font-family:{EMAIL_EDITORIAL_SERIF};"
        "font-size:16px;line-height:1.9;color:#1A1A1A;letter-spacing:0.02em"
    )
    company_rows: list[str] = []
    company_footnotes: list[SimpleNamespace] = []
    for index, holding in enumerate(HOLDINGS, start=1):
        url = long_url("company", index)
        company_rows.append(
            f'<div style="{row_style}"><span style="color:#7A1F2B">'
            f'{holding.name}</span><span style="color:#D9D2BE;margin:0 6px">│</span>'
            f'公司更新了一项与长期竞争力和资本配置相关的关键进展，尚需跟踪后续执行与财务影响。'
            f'<sup><a href="{url}" style="color:#0563C1!important;'
            f'text-decoration:none!important">'
            f'[{index}]</a></sup></div>'
        )
        company_footnotes.append(SimpleNamespace(
            index=index,
            url=url,
            source="Reuters Financial Times 来源存档",
        ))

    macro_rows: list[str] = []
    macro_footnotes: list[SimpleNamespace] = []
    for index, theme in enumerate(("美联储", "地缘政治", "通胀数据"), start=1):
        url = long_url("macro", index)
        macro_rows.append(
            '<p style="margin:0 0 14px 0;font-size:16px;line-height:1.9">'
            f'<span style="color:#7A1F2B;font-weight:600">{theme}。</span>'
            + "全球市场出现了一项需要持续跟踪的宏观变化，政策路径、风险偏好与资产定价之间的传导尚未完全结束，后续数据将决定影响的持续时间。"
            f'<sup><a href="{url}" style="color:#0563C1!important;'
            f'text-decoration:none!important">'
            f'[{index}]</a></sup></p>'
        )
        macro_footnotes.append(SimpleNamespace(
            index=index,
            url=url,
            source="Financial Times 宏观来源存档",
        ))

    figure_summaries = []
    figure_footnotes = []
    for index, person in enumerate(("巴菲特", "黄仁勋", "纳德拉"), start=1):
        url = long_url("voices", index)
        figure_summaries.append(SimpleNamespace(
            person=person,
            items=[SimpleNamespace(
                text="管理层强调长期资本配置将继续围绕可持续回报与业务护城河展开。",
                footnote_index=index,
                source_url=url,
            )],
        ))
        figure_footnotes.append(SimpleNamespace(
            index=index,
            url=url,
            source="Reuters 人物采访存档",
        ))

    frontier_items = [
        SimpleNamespace(
            lab=lab,
            text="新模型更新了推理效率与企业部署能力，可能影响云与算力需求。",
            source_url=long_url("frontier", index),
            source_name="官方发布与 Reuters 核验",
        )
        for index, lab in enumerate(("OpenAI", "Anthropic"), start=1)
    ]
    # Three fully bound, long facts exercise the entire new watchpoint block.
    company_evidence = []
    for index in range(1, 4):
        text = (f"微软计划投资{100 + index}亿美元建设云基础设施，并将持续披露建设进度、"
                "资本投入、客户采用、区域覆盖、项目执行安排以及后续运营数据。")
        company_rows[index - 1] = company_rows[index - 1].replace(
            "公司更新了一项与长期竞争力和资本配置相关的关键进展，尚需跟踪后续执行与财务影响。", text)
        company_evidence.append(dict(original_title=text, original_summary="", excerpt=text,
            output_text=text, validated_text=text, mode="source_extract", url=long_url("company", index),
            published_at="2026-08-06", source_name="Reuters"))
    company_summary = SimpleNamespace(summary_html="".join(company_rows),
                                     footnotes=company_footnotes, evidence=company_evidence)
    judgment = build_judgment_section(sources={"company_news": [company_summary]},
                                     today=datetime(2026, 8, 6).date())
    assert judgment and len(judgment.items) == 3


    from scripts.preview_email import _build_mock_valuations

    html = render_email(
        signals=signals,
        valuations=_build_mock_valuations(),
        generated_at=datetime(2026, 8, 6, 7, 0, tzinfo=UTC),
        header_image_url="cid:header_image",
        holdings_intro="价格与长期均线的距离仍需结合企业基本面与资本配置纪律一并观察。",
        sentiment=sentiment,
        sentiment_verdict={
            "verdict": "今日情绪 · 偏热",
            "argument": "风险偏好回升，但信用利差与波动率尚未同步转向。",
            "score": 68.0,
        },
        company_news=[SimpleNamespace()],
        company_news_summary=company_summary,
        frontier_labs_items=frontier_items,
        figures=[SimpleNamespace()],
        figure_summaries=figure_summaries,
        figure_footnotes=figure_footnotes,
        macro_news=[SimpleNamespace()],
        macro_news_summary=SimpleNamespace(
            summary_html="".join(macro_rows),
            footnotes=macro_footnotes,
        ),
        judgment_section=judgment,
        buffett_13f=_mock_13f_new(),
        jiangsu_fuel_alert=_mock_jiangsu_fuel(),
    )

    assert 'data-judgment-marker="true"' not in html
    assert "油价预告" not in html and "伯克希尔最新 13F" not in html
    assert "本期依据" not in html
    assert all(section in html for section in (
        "持仓信号", "情绪温度计", "昨日动态", "关键发言", "宏观视野",
    ))
    assert "长 期 判 断" not in html
    assert "LONG-TERM VIEW" not in html
    if warning_threshold <= _EMAIL_HTML_WARNING_BYTES:
        assert len(html.encode("utf-8")) < _EMAIL_HTML_WARNING_BYTES
    assert ("render.email_html_oversize" in caplog.text) == (
        len(html.encode("utf-8")) > warning_threshold
    )

    # 超限不能删除来源清单：正文蓝色角标和底部来源必须一一对应。
    soup = BeautifulSoup(html, "html.parser")
    inline_anchors = {anchor.get("href"): anchor for anchor in soup.select("sup a[href]")}
    expected_inline_urls = {
        *(long_url("company", index) for index in range(1, len(HOLDINGS) + 1)),
        *(long_url("macro", index) for index in range(1, 4)),
        *(long_url("voices", index) for index in range(1, 4)),
        *(long_url("frontier", index) for index in range(1, 3)),
    }
    assert expected_inline_urls <= inline_anchors.keys()
    source_anchors = {anchor.get("href"): anchor for anchor in soup.select("a.source-link")}
    assert len(soup.select('tr[data-source-list="true"]')) == 4
    assert expected_inline_urls <= source_anchors.keys()
    def computed_style(node):
        declarations = node.get("style", "")
        for sheet in soup.find_all("style"):
            for name in node.get("class", []):
                match = re.search(r"\." + re.escape(name) + r"\{([^}]+)\}", sheet.get_text())
                if match:
                    declarations += ";" + match[1]
        return declarations
    for url in expected_inline_urls:
        assert source_anchors[url].get_text(strip=True)
        assert "color:#0563C1!important" in computed_style(source_anchors[url])
        assert "font-size:11.5px" in computed_style(source_anchors[url])
        assert source_anchors[url].get("target") == "_blank"
        style = computed_style(inline_anchors[url])
        assert "color:#0563C1!important" in style
        assert "text-decoration:none!important" in style
