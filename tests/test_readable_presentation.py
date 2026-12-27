"""Presentation is replayable without weakening or replacing checked evidence."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from src.collectors.macro_news import MacroNewsItem
from src.processors.macro_filter import _rebuild_safe_html
from src.processors.news_presentation import (
    PRESENTATION_VERSION,
    present,
    replay_presentation,
    voice_text,
)
from src.processors.news_selection import factual_excerpt
from src.processors.thesis.extractor import _verified_grounding_row

TITLE = "Treasury yields rise 2% as traders look ahead to a monthly jobs report"
LEAD = "U.S. Treasury yields rose on Friday as traders looked ahead to a monthly jobs report."
SOURCE = TITLE + "\n" + LEAD
CLAUSE = "交易员关注月度就业报告"
FULL = f"美债收益率上涨2%，{CLAUSE}。周五美国国债收益率上升，{CLAUSE}。"
COMPACT = f"美债收益率上涨2%。周五美国国债收益率上升，{CLAUSE}。"


def test_headline_and_lead_share_one_observation_but_keep_both_market_facts():
    news = MacroNewsItem(
        TITLE, datetime(2026, 9, 18, tzinfo=UTC), "https://example.com/yield", "Source",
        summary=LEAD,
    )
    news.source_excerpt = factual_excerpt(news)
    assert news.source_excerpt == SOURCE
    news.translated_excerpt = FULL
    evidence = []
    html, notes = _rebuild_safe_html(f"美债市场。{FULL} [1]", [news], evidence=evidence)
    row, = evidence
    output = row["output_text"]
    assert output == COMPACT and output in html and html.count(CLAUSE) == 1
    assert [note.url for note in notes] == [news.url]
    assert row["validated_text"] == FULL and row["excerpt"] == SOURCE
    assert "shared_headline_background" in row["presentation_operations"]
    assert replay_presentation(FULL, row) == output
    assert replay_presentation(FULL, dict(row, presentation_version=24)) == FULL
    assert _verified_grounding_row(SimpleNamespace(text=output), row)
    assert not _verified_grounding_row(SimpleNamespace(text=output), dict(row, presentation_version=24))


def test_preserve_independent_background_at_end_of_lead():
    source = SOURCE[:-1] + " during a quiet trading session."
    tail = "当天交投清淡。"
    assert present(FULL + tail, original_text=source).text == COMPACT + tail


@pytest.mark.parametrize(("original", "text"), [
    (SOURCE.replace("\n", " "), FULL),
    (SOURCE.replace("jobs", "inflation", 1), FULL),
    (SOURCE.replace("report.", "report from Canada."), FULL),
    (SOURCE, FULL.replace("就业", "通胀", 1)),
    (SOURCE, FULL.replace("交易员关注", "交易员可能关注")),
    (SOURCE, FULL.replace("月度", "4月")),
    (SOURCE, FULL.replace(CLAUSE, f"“{CLAUSE}”")),
    (SOURCE, FULL.replace(CLAUSE, "央行决定维持利率不变")),
    (SOURCE, "如果" + FULL),
])
def test_do_not_guess_at_similar_or_qualified_clauses(original, text):
    shown = present(text, original_text=original)
    assert shown.text == text
    assert "shared_headline_background" not in shown.operations


@pytest.mark.parametrize(("quoted", "label"), [
    ("fully recovered", "完全康复"),
    ("very confident", "很有信心"),
    ("80% ready", "80%就绪"),
])
def test_quoted_fragments_preserve_quote_boundary_and_subsequent_action(quoted, label):
    original = f"Acme CEO Jane Smith says she's ‘{quoted}’ and commits to improving operations."
    checked = f"Acme CEO Jane Smith表示自己“{label}”，并承诺改善运营"
    binding = {"person": "Jane Smith", "kind": "named_speech", "excerpt": original}
    row = {
        "presentation_version": PRESENTATION_VERSION,
        "presentation_speaker": "Jane Smith",
        "speaker_attribution": binding,
        "excerpt": original,
    }
    assert replay_presentation(checked, row) == f"我“{label}”，并承诺改善运营"
    assert replay_presentation(checked, dict(row, presentation_version=27)) == checked + "。"
    assert replay_presentation(checked, dict(row, presentation_version=24)) == f"“{label}”，并承诺改善运营。"


def test_warning_is_a_signed_risk_statement():
    binding = {"person": "Jane Smith", "kind": "named_speech",
               "excerpt": "Acme CEO Jane Smith warns of weaker demand."}
    text = "Acme首席执行官Jane Smith警告，需求有走弱的风险"
    assert voice_text(text, "Jane Smith", binding=binding, _version=27) == text + "。"
    assert voice_text(text, "Jane Smith", binding=binding) == "需求有走弱的风险"
    assert voice_text(text, "Jane Smith", binding=binding, _version=24) == "警告，需求有走弱的风险"
    assert voice_text(text, "John Smith", binding=binding) == text
    assert voice_text(text + "。", "Jane Smith", binding=binding, _version=27) == text + "。"
    assert voice_text(text + "。", "Jane Smith", binding=binding) == "需求有走弱的风险。"


def test_contrast_after_quoted_label_is_not_part_of_the_quote():
    original = "Example Bank CFO Jane Smith says she is ‘confident’ but rules out a second bid."
    binding = {"person": "Jane Smith", "kind": "named_speech", "excerpt": original}
    text = "Example Bank CFO Jane Smith表示自己“有信心”，但排除了第二次出价的可能"
    assert voice_text(text, "Jane Smith", binding=binding, _version=27) == text + "。"
    assert voice_text(text, "Jane Smith", binding=binding) == "我“有信心”，但排除了第二次出价的可能"
