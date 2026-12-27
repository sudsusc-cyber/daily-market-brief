"""Check the prose and source links a reader sees in the complete issue."""

from datetime import UTC, datetime

from bs4 import BeautifulSoup

from src.collectors.macro_news import MacroNewsItem
from src.processors.figure_filter import FigureKeyPoint, FigureSummary, assign_footnotes
from src.processors.macro_filter import _rebuild_safe_html
from src.processors.translator import _instruction
from src.renderer.render import render_email

NOW = datetime(2026, 6, 21, tzinfo=UTC)
NOTE = "报道日期 06-20 · 发言日期未独立确认"


def _voices(first, second, second_note=NOTE, *, first_note=NOTE):
    summaries = [
        FigureSummary(person=person, person_en=en, items=[
            FigureKeyPoint(text=text, source_name=f"Paper {n}", source_url=f"https://example.org/{n}", date_note=note)
        ])
        for n, (person, en, text, note) in enumerate([
            ("黄仁勋", "Jensen Huang", first, first_note),
            ("杰米·戴蒙", "Jamie Dimon", second, second_note),
        ], 1)
    ]
    html = render_email(
        signals=[], generated_at=NOW, figures=[True], figure_summaries=summaries,
        figure_footnotes=assign_footnotes(summaries),
    )
    return BeautifulSoup(html, "html.parser")


def test_keep_credits_and_links_without_shared_unconfirmed_date():
    doc = _voices("首席执行官黄仁勋表示，公司将增加投资。", "杰米·戴蒙警告，利率仍有上升风险")
    text = doc.get_text()
    for fragment in ("黄仁勋", "杰米·戴蒙"):
        assert text.count(fragment) == 1
    assert "报道日期" not in text and "发言日期未独立确认" not in text
    assert "上升风险。[2]" in text and "投资。。" not in text
    for n in (1, 2):
        links = doc.select(f'a[href="https://example.org/{n}"]')
        assert [a.get_text(strip=True) for a in links] == [f"[{n}]", f"[{n}] Paper {n}"]


def test_keep_byline_for_unattributed_quotes_without_mixed_reporting_dates():
    doc = _voices("“还要等多久？”", "他与杰米·戴蒙讨论了利率。", "报道日期 06-19")
    text = doc.get_text()
    assert "“还要等多久？”[1]" in text
    assert text.count("黄仁勋") == 1 and text.count("杰米·戴蒙") == 2
    assert "报道日期" not in text and "发言日期未独立确认" not in text


def test_shared_and_separate_reporting_dates_leave_only_the_source_links():
    for first in (NOTE, "报道日期 06-20"):
        for second in (first, first.replace("06-20", "06-19")):
            doc = _voices("订单没有取消。", "贷款额度不变。", second, first_note=first)
            sources = doc.select("a.source-link")
            assert sources[0].parent.get_text(" ", strip=True) == "[1] Paper 1 [2] Paper 2"


def test_disjoint_events_keep_full_text_with_ordered_citations_at_paragraph_end():
    rows = [
        MacroNewsItem("中东航运受阻，伊朗附近的油轮遇袭。", NOW, "https://example.org/1", "A"),
        MacroNewsItem("伊拉克发生无人机袭击，伊朗指责美国发动了此次袭击。", NOW, "https://example.org/2", "B"),
    ]
    html, notes = _rebuild_safe_html("<p>中东局势。[1][2]</p>", rows)
    doc = BeautifulSoup(html, "html.parser")
    facts = doc.select("p [data-macro-fact]")
    assert len(doc.select("p")) == 1 and len(facts) == len(notes) == 2
    assert [fact.get_text() for fact in facts] == [row.title for row in rows]
    assert doc.select_one("p").get_text().endswith("[1][2]")
    assert [a["href"] for a in doc.select("sup a")] == [row.url for row in rows]


def test_only_relevant_context_reaches_each_translation_request():
    assert "公司简介" not in _instruction(["Oil rises amid a global supply crisis."])
    assert "公司简介" in _instruction(["The group, a leading software provider, plans to expand."])
    assert "共同信息只写一次" in _instruction(["Yields rise\nYields rose on Monday."])
    assert "共同信息只写一次" not in _instruction(["Yields rose on Monday."])


def test_choose_purpose_over_biography_only_for_matching_product_launch():
    from src.collectors.company_news import NewsItem
    from src.processors.news_selection import factual_excerpt

    title = "Example Launches Three New Cloud Tools to Help Researchers Use Microsoft Azure"
    summary = ("Example, an accredited Microsoft solutions partner, has launched three cloud tools "
               "for researchers using Microsoft Azure.")
    news = NewsItem(title, NOW, "https://example.org/a", "Paper", summary=summary, holding_ticker="MSFT")
    assert factual_excerpt(news) == title
    for change in ("two", "three trial", "three $10"):
        news.summary = summary.replace("three", change)
        assert factual_excerpt(news) == news.summary


def test_drop_promotional_claim_only_when_both_languages_identify_the_same_firm():
    from src.processors.news_presentation import present

    original = "Example Corp, a leading global software company, today announced an acquisition."
    checked = "全球领先的软件公司Example Corp今日宣布一项收购。"
    clean = present(checked, original_text=original)
    assert clean.text == "Example Corp今日宣布一项收购。"
    assert "wire_promotion" in clean.operations
    assert present(checked, original_text=original, _version=24).text == checked
    assert present(checked, original_text=original.replace("Example", "Beta")).text == checked
    assert present(checked, original_text="").text == checked
