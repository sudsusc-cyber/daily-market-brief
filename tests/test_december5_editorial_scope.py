from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from src.config import COMPANY_HOLDINGS
from src.processors.figure_filter import _parse_output_result
from src.processors.macro_filter import _rebuild_safe_html
from src.processors.news_selection import macro_candidate, meaningful_quote


def article(title, summary, *, translated='', excerpt=''):
    return SimpleNamespace(title=title, summary=summary, snippet=summary, source='Source',
                           url='https://example.org/article', published_at=datetime(2026, 12, 5, tzinfo=UTC),
                           source_excerpt=excerpt or summary, translated_excerpt=translated)


def test_removed_holdings_are_not_company_news_collection_targets():
    tickers = {h.ticker for h in COMPANY_HOLDINGS}
    assert not {'0700.HK', '9992.HK'} & tickers
    assert 'TSM' in tickers


@pytest.mark.parametrize('title,summary', [
    ('CEO testimony: five takeaways', 'Transcript shows CEO denied additional affairs but discussed devices.'),
    ('Founder discussed his extramarital affair', 'The founder spoke at a hearing.'),
    ('高管的私生活', '他回应婚外情传闻。'),
])
def test_personal_life_not_selected_for_macro_or_voices(title, summary):
    item = article(title, summary)
    assert not macro_candidate(item)
    assert not meaningful_quote(item)
    assert not _rebuild_safe_html('<p>宏观观察。[1]</p>', [item], [])[0]


@pytest.mark.parametrize('text', [
    'The central bank announced a new interest rate decision.',
    'The company said it hired a new chief financial officer.',
    'Parliament opened an inquiry into data security rules for companies.',
])
def test_substantive_policy_and_business_are_not_broadly_filtered(text):
    assert macro_candidate(article(text, text))


def test_unnamed_executive_excerpt_cannot_become_self_contained_macro_news():
    item = article('Nvidia filing delay raises questions for chip group',
                   'Improper tone at the top casts doubt over quality of financial reporting.',
                   translated='高层基调不当，令财务报告质量受到质疑。')
    assert macro_candidate(item)
    assert not _rebuild_safe_html('<p>宏观观察。[1]</p>', [item], [])[0]


def test_august_four_point_admission_is_applied_even_with_person_identity():
    item = article('Alice said the factory will expand capacity',
                   'Alice said the factory will expand capacity.',
                   translated='Alice 表示工厂将扩大产能。')
    parsed = _parse_output_result('▦ 1: yes | score=3 | Alice 表示工厂将扩大产能。',
                                  [item], person='Alice', person_en='Alice')
    assert not parsed.items
