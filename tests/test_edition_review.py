"""Final issue checks bind each write-up to its local evidence."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from src.collectors.company_news import NewsItem
from src.collectors.macro_news import MacroNewsItem
from src.processors.edition_review import EditionReview
from src.processors.macro_filter import _rebuild_safe_html
from src.processors.news_summarizer import _rebuild_safe_summary

NOW = datetime(2026, 9, 25, tzinfo=UTC)


def macro():
    rows = [
        MacroNewsItem(title, NOW, f"https://example.org/{n}", "Wire")
        for n, title in enumerate(
            [
                "英国央行下调政策利率 25 个基点。",
                "英国央行下调政策利率 25 个基点。",
                "英国央行公布新的资产购买计划。",
                "油轮遇袭后，国际原油价格上涨。",
            ]
        )
    ]
    evidence = []
    html, notes = _rebuild_safe_html("<p>[1][2][3][4]</p>", rows, evidence)
    return SimpleNamespace(summary_html=html, footnotes=notes, evidence=evidence)


def company():
    rows = [
        NewsItem(
            "苹果与微软签署了新的供应合同。",
            NOW,
            "https://example.org/joint",
            "Wire",
            holding_ticker="AAPL",
            related_holding_tickers=("MSFT",),
        ),
        NewsItem(
            "苹果宣布收购一家芯片企业。",
            NOW,
            "https://example.org/buy",
            "Paper",
            holding_ticker="AAPL",
        ),
    ]
    return _rebuild_safe_summary(
        "<strong>苹果</strong> —— [1][2]\n<strong>微软</strong> —— [1]", rows
    )


@pytest.mark.parametrize(("section", "make"), [("company", company), ("macro", macro)])
def test_complete_copy_excludes_unsupported_additions_and_swapped_footnotes(section, make):
    obj = make()
    assert EditionReview().accept(section, obj)
    soup = BeautifulSoup(obj.summary_html, "html.parser")
    blocks = soup.find_all("div" if section == "company" else "p")
    assert len(blocks) > 1
    if section == "company":
        assert "苹果 / 微软" in soup.get_text()
    else:
        assert len(obj.footnotes) == 4
    blocks[0].append("供需将因此逆转。")
    obj.summary_html = str(soup)
    assert not EditionReview().accept(section, obj)
    blocks[0].contents[-1].extract()
    first, second = (block.find("sup") for block in blocks[:2])
    placeholder = soup.new_tag("span")
    first.replace_with(placeholder)
    second.replace_with(first)
    placeholder.replace_with(second)
    obj.summary_html = str(soup)
    review = EditionReview()
    assert not review.accept(section, obj)
    assert "source_mismatch" in review.checks[-1]["reject"]


@pytest.mark.parametrize(
    "change", [None, {"output_text": []}, {"url": []}, {"supporting_sources": [None]}]
)
def test_bad_evidence_is_one_rejection_and_does_not_disable_other_sections(change):
    row = macro()
    row.evidence[0] = None if change is None else dict(row.evidence[0], **change)
    review = EditionReview()
    assert not review.accept("macro", row)
    assert review.accept("company", company())
    assert review.audit()["rejected"] == 1


def test_multiple_sources_for_one_verified_company_fact():
    rows = [
        NewsItem(
            "微软宣布收购一家云计算企业。",
            NOW,
            f"https://example.org/{n}",
            "Wire",
            holding_ticker="MSFT",
        )
        for n in range(2)
    ]
    obj = _rebuild_safe_summary("<strong>微软</strong> —— [1][2]", rows)
    assert len(obj.evidence) == 1
    assert len(obj.evidence[0]["supporting_sources"]) == 1
    assert EditionReview().accept("company", obj)
    obj.evidence[0]["supporting_sources"] = []
    assert not EditionReview().accept("company", obj)


def test_unverified_sentence_inside_the_fact_is_detected():
    obj = macro()
    text = obj.evidence[0]["output_text"]
    obj.summary_html = obj.summary_html.replace(text, text + "下一次会议还将降息。")
    assert not EditionReview().accept("macro", obj)
