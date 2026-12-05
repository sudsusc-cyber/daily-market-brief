from datetime import UTC, datetime

import pytest

from src.collectors.figures import (
    _FINNHUB_FALLBACK_ALIASES,
    _FINNHUB_FALLBACK_TICKERS,
    FIGURES,
    FigureMention,
)
from src.processors.figure_filter import _FIGURE_PRIORITY
from src.processors.speaker_attribution import attribution


@pytest.mark.parametrize(('display', 'english', 'ticker'), [
    ('约翰·特努斯', 'John Ternus', 'AAPL'),
    ('蒂姆·库克', 'Tim Cook', 'AAPL'),
    ('罗恩·瓦克里斯', 'Ron Vachris', 'COST'),
    ('迈克尔·米巴赫', 'Michael Miebach', 'MA'),
    ('霍华德·马克斯', 'Howard Marks', None),
    ('杰米·戴蒙', 'Jamie Dimon', 'JPM'),
])
def test_person_is_searchable_prioritized_and_attributed(display, english, ticker):
    rows = [row for row in FIGURES if row[0] == display]
    assert len(rows) == 1 and rows[0][3] == english and english in rows[0][1]
    assert display in _FIGURE_PRIORITY
    assert english in _FINNHUB_FALLBACK_ALIASES[display]
    assert _FINNHUB_FALLBACK_TICKERS.get(display) == ticker
    source = FigureMention(f'{english} said demand growth will continue.', '',
                           datetime.now(UTC), 'https://example.com/news', 'Source')
    assert attribution(source, display, english)


@pytest.mark.parametrize(('display', 'english', 'other'), [
    ('霍华德·马克斯', 'Howard Marks', 'John Marks'),
    ('蒂姆·库克', 'Tim Cook', 'James Cook'),
    ('杰米·戴蒙', 'Jamie Dimon', 'Peter Dimon'),
])
def test_same_surname_does_not_prove_speaker_identity(display, english, other):
    source = FigureMention(f'{other} said demand growth will continue.', '',
                           datetime.now(UTC), 'https://example.com/news', 'Source')
    assert not attribution(source, display, english)
