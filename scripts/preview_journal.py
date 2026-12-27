"""离线生成《朝闻录》样刊。运行 uv run python scripts/preview_journal.py [--output 文件名]。"""

from __future__ import annotations

import argparse
import base64
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.preview_email import _build_logo_cids, _inline_logos_as_data_uri  # noqa: E402
from src.collectors.sentiment import SentimentBundle, SentimentMetric  # noqa: E402
from src.collectors.stocks import StockSignal, _judge_signal  # noqa: E402
from src.config import HOLDINGS  # noqa: E402
from src.processors.figure_filter import FigureKeyPoint, FigureSummary  # noqa: E402
from src.processors.macro_filter import MacroNewsSummary  # noqa: E402
from src.processors.news_summarizer import CompanyNewsSummary  # noqa: E402
from src.processors.sentiment_judge import score_sentiment  # noqa: E402
from src.renderer.render import render_email  # noqa: E402


def _sample_signals() -> list[StockSignal]:
    # 虚构收盘价、120 周线、200 周线、250 日线。信号和距线幅度按正式规则计算。
    prices = {
        "MSFT": (414.00, 400.00, 359.20, None),
        "GOOG": (198.40, 185.60, 152.30, None),
        "AAPL": (232.80, 215.60, 188.10, None),
        "BRK.B": (482.10, 451.20, 388.40, None),
        "QQQM": (310.00, 270.00, 230.00, None),
        "NVDA": (169.00, 176.75, 96.22, 212.40),
        "TSM": (187.80, 168.20, 132.40, 190.60),
        "COST": (968.45, 875.20, 720.40, None),
        "MA": (512.30, 478.20, 412.60, None),
        "MCO": (478.30, 502.80, 390.50, None),
        "KO": (64.20, 68.40, 60.10, None),
        "LIN": (445.80, 462.10, 398.40, None),
        "AXP": (295.40, 281.50, 258.10, None),
    }
    signals = []
    for holding in HOLDINGS:
        close, w120, w200, d250 = prices[holding.ticker]
        signals.append(
            StockSignal(
                holding=holding,
                last_close=close,
                sma_120=w120,
                sma_200=w200,
                sma_250d=d250,
                delta_120=(close - w120) / w120,
                delta_200=(close - w200) / w200,
                signal=_judge_signal(close, w120, w200, ticker=holding.ticker, sma_250d=d250),
            )
        )
    return signals


def render_preview() -> str:
    generated_at = datetime(2026, 11, 18, 6, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    sentiment = SentimentBundle(
        metrics=[
            SentimentMetric("CNN Fear & Greed", 45.0, 60.1, None),
            SentimentMetric("VIX", 25.2, 18.5, None),
            SentimentMetric("DXY", 101.7, 100.2, None),
            SentimentMetric("高收益债利差", 4.05, 3.80, None, unit="%"),
        ],
        fetched_at=generated_at.astimezone(UTC),
    )
    verdict = score_sentiment(sentiment)
    if verdict is None:
        raise ValueError("样例数据不足以计算情绪分数")
    verdict["argument"] = "恐惧与贪婪指数回落，VIX 升至 25.2，市场情绪由中性转为偏冷。"
    previous = {holding.ticker: "NONE" for holding in HOLDINGS}
    previous["NVDA"] = "DCA"
    voice = FigureSummary(
        person="投资人手记（虚构）",
        items=[
            FigureKeyPoint(
                text="我把去年的订单逐笔翻了一遍，想看看有多少客户今年又回来了。",
                source_url="",
                source_name="样刊",
            )
        ],
    )
    html = render_email(
        generated_at=generated_at,
        journal_v2=True,
        previous_issue={"date": "2026-11-17", "score": 58.1, "signals": previous},
        signals=_sample_signals(),
        logo_cids=_build_logo_cids(),
        header_image_url="cid:header_image",
        sentiment=sentiment,
        sentiment_verdict=verdict,
        company_news_summary=CompanyNewsSummary(
            summary_html=(
                '<div><span style="color:#7A1F2B">微软</span>　云服务新增两家长期客户，'
                "首批算力将在明年一季度交付。</div>"
            )
        ),
        figures=[voice],
        figure_summaries=[voice],
        macro_news_summary=MacroNewsSummary(
            summary_html="<p>美国零售额环比增长 0.2%，低于上月的 0.5%，主要拖累来自汽车销售。</p>"
        ),
    )
    # 仅在离线文件中标明样刊、嵌入本地图片，保留正式渲染的版心和字号。
    header = (ROOT / "assets" / "fallback_header_2x1.jpg").read_bytes()
    html = html.replace(
        "cid:header_image", "data:image/jpeg;base64," + base64.b64encode(header).decode("ascii")
    )
    html = html.replace("Morning&nbsp;&nbsp;Journal", "Morning&nbsp;&nbsp;Journal · 虚构样刊")
    html = html.replace("行情：Yahoo Finance", "行情为虚构示例")
    html = html.replace("本邮件由开源的私人晨报系统发送", "离线样刊 · 行情和文字均为虚构")
    return _inline_logos_as_data_uri(html)


def main() -> None:
    parser = argparse.ArgumentParser(description="用虚构数据离线生成《朝闻录》样刊")
    parser.add_argument("--output", type=Path, default=Path("build/journal-preview.html"))
    output = parser.parse_args().output
    html = render_preview()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html, encoding="utf-8")
    print(f"已生成离线样刊 {output}（行情和文字均为虚构，未发送邮件）")


if __name__ == "__main__":
    main()
