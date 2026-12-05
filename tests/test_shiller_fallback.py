from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace

import pytest

from src.collectors import sentiment


def page(timestamp, value='37.8'):
    return f'<div>Date: {format_datetime(timestamp)} (Updated every 10 minutes) <h3>Shiller PE: {value} <font>( -1.47%)</font></h3></div>'


def response(body):
    return SimpleNamespace(text=body, raise_for_status=lambda: None)


def test_primary_failure_uses_dated_current_backup(monkeypatch):
    now = datetime.now(UTC)
    monkeypatch.setattr(sentiment, '_fetch_multpl_shiller_pe', lambda: (_ for _ in ()).throw(ConnectionError()))
    monkeypatch.setattr(sentiment.requests, 'get', lambda *args, **kwargs: response(page(now)))
    metric = sentiment._fetch_shiller_pe()
    assert metric.current == 37.8
    assert metric.observed_at == now.date().isoformat()
    assert metric.source == 'https://www.gurufocus.com/shiller-PE.php'


@pytest.mark.parametrize('body', [
    page(datetime.now(UTC) - timedelta(days=2)),
    page(datetime.now(UTC) + timedelta(days=2)),
    '<h3>Shiller PE: 37.8</h3>',
    page(datetime.now(UTC), '0'),
    page(datetime.now(UTC)) + page(datetime.now(UTC)),
])
def test_rejects_stale_future_missing_zero_or_ambiguous_backup(monkeypatch, body):
    monkeypatch.setattr(sentiment.requests, 'get', lambda *args, **kwargs: response(body))
    with pytest.raises(ValueError):
        sentiment._fetch_gurufocus_shiller_pe()
