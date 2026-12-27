"""Selection must always return intact source text, never a blended claim."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from src.collectors.company_news import NewsItem
from src.collectors.macro_news import MacroNewsItem
from src.processors.news_selection import company_candidate, factual_excerpt, publishable_excerpt
from src.processors.source_grounding import checked_excerpt, grounded_text, source_sentences
from src.processors.thesis.extractor import _verified_grounding_row

PUBLISHED = datetime(2026, 7, 3, tzinfo=UTC)


def report(ticker, title, summary):
    return NewsItem(
        title, PUBLISHED, "https://example.org/news", "Wire", summary=summary, holding_ticker=ticker
    )


@pytest.mark.parametrize(
    ("ticker", "headline", "lead"),
    [
        (
            "GOOG",
            "Harbor Signs a Cloud Contract With Google for Clinics in Norway",
            "Harbor, a leading insurer, has signed a contract with Google.",
        ),
        (
            "AAPL",
            "Orion Acquires Two Plants From Apple in Ontario for Local Production",
            "Orion, an industrial manufacturer, has acquired two plants from Apple in Ontario.",
        ),
        (
            "NVDA",
            "Nvidia Releases Tools for Rail Operators in France",
            "Nvidia, a global technology company, has released tools for rail operators in France.",
        ),
        (
            "MSFT",
            "Summit Signs Two Contracts to Install Microsoft Equipment for Hospitals in Canada",
            "Summit, a Microsoft partner, has signed two contracts for hospitals in Canada.",
        ),
    ],
)
def test_substantive_action_or_clean_sentence_beats_introductory_profile(ticker, headline, lead):
    item = report(ticker, headline, lead)
    assert company_candidate(item, ticker)
    assert publishable_excerpt(item, lead)
    assert factual_excerpt(item) == headline
    assert headline in source_sentences(item)
    assert (item.title, item.summary) == (headline, lead)


@pytest.mark.parametrize(
    "detail",
    [
        "two clinics in Sweden",
        "clinics in Sweden for $40 million",
        "clinics in Sweden if regulators approve",
        "clinics in Sweden subject to a vote",
        "clinics in Sweden through 2028",
        "clinics in Sweden on Monday",
        "clinics in Finland",
        "a pilot in Sweden",
        "clinics in Sweden and Denmark",
    ],
)
def test_disclosures_in_a_profile_lead_cannot_be_sacrificed_for_style(detail):
    headline = "Harbor Signs a Cloud Contract With Google for Clinics in Sweden"
    lead = f"Harbor, a global leader in insurance, has signed a contract with Google for {detail}."
    item = report("GOOG", headline, lead)
    assert factual_excerpt(item) == lead


@pytest.mark.parametrize(
    "headline",
    [
        "Orion Signs a Cloud Contract With Google for Clinics in Norway",
        "Harbor Renews a Cloud Contract With Google for Clinics in Norway",
        "Harbor Signs a Cloud Agreement With Google for Clinics in Norway",
        "Harbor May Sign a Cloud Contract With Google for Clinics in Norway",
        "Harbor Signs a Groundbreaking Contract With Google for Clinics in Norway",
        "Harbor Signs a Cloud Contract With a Hospital Group",
    ],
)
def test_never_switch_actor_action_object_certainty_or_holding(headline):
    lead = "Harbor, a regional insurer, has signed a contract with Google."
    item = report("GOOG", headline, lead)
    assert factual_excerpt(item) == lead


def test_explicit_holding_role_does_not_override_changed_place_or_amount():
    title = "Summit Signs Two Contracts to Install Microsoft Equipment for Hospitals in Canada"
    for terms in (
        "three contracts for hospitals in Canada",
        "two contracts for hospitals in Ireland",
    ):
        lead = f"Summit, a Microsoft partner, has signed {terms}."
        assert factual_excerpt(report("MSFT", title, lead)) == lead


def test_more_detailed_complete_lead_can_win_without_splicing_sentences():
    first = "Microsoft signed a supply contract for hospitals."
    second = "Microsoft signed a supply contract for hospitals with two wholesalers."
    item = report("MSFT", "Microsoft Signs a Supply Contract for Hospitals", first + " " + second)
    assert factual_excerpt(item) == second
    assert second in source_sentences(item)


@pytest.mark.parametrize(
    ("ticker", "title", "summary"),
    [
        (
            "COST",
            "Costco Faces Uneven Operating Conditions",
            "Costco warehouse volumes grew by 12% in the last quarter.",
        ),
        (
            "TSM",
            "TSMC reviews factory demand",
            "TSMC chip shipments fell by 7% over the previous year.",
        ),
    ],
)
def test_measured_operating_change_beats_a_vague_heading(ticker, title, summary):
    item = report(ticker, title, summary)
    assert factual_excerpt(item) == summary
    assert summary in source_sentences(item)


@pytest.mark.parametrize(
    "other",
    [
        "Rival shipment volumes grew by 12% over the last quarter.",
        "Costco warehouse volumes grew again last year.",
        "Costco warehouse volumes grew by 12% in some regions.",
        "Costco shares rose 18% last year as warehouse volumes grew.",
    ],
)
def test_operating_measure_needs_issuer_change_quantity_and_period(other):
    title = "Costco Faces Uneven Operating Conditions"
    assert factual_excerpt(report("COST", title, other)) == title


def test_source_bound_measured_excerpt_replays_without_changing_archive_fields():
    item = report(
        "TSM",
        "TSMC reviews factory demand",
        "TSMC chip shipments fell by 7% over the previous year.",
    )
    item.source_excerpt = factual_excerpt(item)
    item.translated_excerpt = "台积电芯片出货量去年下降了 7%。"
    assert checked_excerpt(item) == (item.summary, item.translated_excerpt)
    output, rows = grounded_text(item.translated_excerpt, [item])
    assert output and len(rows) == 1
    assert _verified_grounding_row(SimpleNamespace(text=output), rows[0])
    assert not _verified_grounding_row(
        SimpleNamespace(text=output),
        dict(rows[0], original_summary=item.summary.replace("7%", "6%")),
    )


def test_company_preferences_do_not_change_macro_context():
    row = MacroNewsItem(
        "Canada cuts rates for a second time",
        PUBLISHED,
        "https://example.org/rates",
        "Wire",
        summary="The central bank cut borrowing costs by 25 basis points.",
    )
    assert factual_excerpt(row) == row.title + "\n" + row.summary


def test_joint_release_uses_a_clean_heading_only_for_the_same_unqualified_action():
    title = "Delta and Apple Launch Thermal Sensors for Medical Devices"
    lead = (
        "Delta, a leading manufacturer, and Apple, a global technology company, "
        "today announced the launch of thermal sensors for medical devices."
    )
    assert factual_excerpt(report("AAPL", title, lead)) == title
    for other in (
        lead.replace("medical devices.", "medical devices in Sweden."),
        lead.replace("thermal sensors", "twelve thermal sensors"),
        lead.replace("the launch", "the cancellation"),
        lead.replace("thermal sensors", "optical receivers"),
        lead.replace("Delta", "Orion"),
    ):
        assert factual_excerpt(report("AAPL", title, other)) == other


def test_wire_dateline_cannot_hide_a_missing_grammatical_subject():
    title = "Cobalt Wins a New Supply Contract With Nvidia"
    broken = (
        "DUBLIN, IE / Sample Wire / July 3, 2026 / , a regional supplier, "
        "today announced a new supply contract with Nvidia."
    )
    item = report("NVDA", title, "The shipment will leave by rail. " + broken)
    assert not publishable_excerpt(item, broken)
    assert factual_excerpt(item) == title


@pytest.mark.parametrize("label", ["Plus:", "Also:", "In other news:", "Elsewhere:", "另讯："])
def test_other_stories_cannot_replace_the_headline_or_return_as_split_sentences(label):
    fact = "Canada and Japan extend tariff relief for nine months"
    title = "The Weekly Policy Briefing: " + fact
    extra = "A retailer cuts prices. An airline reports a loss."
    item = MacroNewsItem(
        title, PUBLISHED, "https://example.org/digest", "Wire", summary=f"{label} {extra}"
    )
    assert factual_excerpt(item) == fact
    assert fact in source_sentences(item)
    assert item.summary not in source_sentences(item)
    assert "An airline reports a loss." not in source_sentences(item)


def test_keep_a_complete_main_story_before_other_headlines():
    fact = "Canada reduced its tariff on imported textiles by five percentage points."
    item = MacroNewsItem(
        "Canada adjusts textile tariffs",
        PUBLISHED,
        "https://example.org/textiles",
        "Wire",
        summary=f"{fact} Plus: A new railway opens. Copper prices fall.",
    )
    assert factual_excerpt(item) == fact
    assert "Copper prices fall." not in source_sentences(item)


@pytest.mark.parametrize(
    "tail", ["2028 Energy, Shipping and Trade Outlook", "Daily Market Digest", "年度行业展望"]
)
def test_periodical_tail_does_not_enter_translation_or_return_from_old_evidence(tail):
    fact = "Apple must seek approval for its proposed acquisition"
    item = report("AAPL", f"{fact} | {tail}", "")
    assert factual_excerpt(item) == fact
    assert fact in source_sentences(item)
    assert item.title not in source_sentences(item)


@pytest.mark.parametrize(
    "tail",
    ["2028 Revenue Outlook", "Rival warns of supply risks", "Subject to regulatory approval"],
)
def test_pipe_alone_cannot_erase_a_second_clause_or_financial_qualifier(tail):
    item = report("AAPL", f"Apple announces new investment | {tail}", "")
    assert factual_excerpt(item) == item.title
