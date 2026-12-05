from datetime import UTC, datetime

from bs4 import BeautifulSoup

from src.collectors.sentiment import METRIC_NAMES, SentimentBundle, SentimentMetric
from src.processors.sentiment_judge import _format_input, score_sentiment
from src.renderer.render import render_email


def test_retired_metric_is_ignored_by_score_prompt_and_template():
    now = datetime.now(UTC)
    metric = lambda name, value: SentimentMetric(name, value, None, None)  # noqa: E731
    live = [metric('CNN Fear & Greed', 45), metric('VIX', 20),
            metric('DXY', 100), metric('高收益债利差', 3)]
    with_old = SentimentBundle(live + [metric('Shiller PE', 99)], now)
    without_old = SentimentBundle(live, now)
    assert score_sentiment(with_old) == score_sentiment(without_old)
    assert score_sentiment(without_old)['coverage']['effective_weight_pct'] == 100
    assert 'Shiller' not in _format_input(with_old, '中性', 50)
    html = render_email(signals=[], generated_at=now, sentiment=with_old)
    text = BeautifulSoup(html, 'html.parser').get_text(' ', strip=True)
    assert 'Shiller' not in text and '席勒' not in text
    assert 'Shiller PE' not in METRIC_NAMES
    assert len(METRIC_NAMES) == 4
    assert 'VIX' in text
