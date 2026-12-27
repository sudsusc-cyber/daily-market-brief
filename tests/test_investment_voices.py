"""Editorial screening uses the verified source sentence, never a generated gloss."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from src.collectors.figures import FigureBundle, FigureMention
from src.processors.figure_filter import (
    _parse_output_result,
    candidate_window,
    filter_one,
    translation_window,
)
from src.processors.news_selection import factual_excerpt


def bundle(*titles):
    items = [
        FigureMention(title, "", datetime(2026, 12, 22, tzinfo=UTC), f"https://example.com/{i}", "Source")
        for i, title in enumerate(titles)
    ]
    return FigureBundle("纳德拉", "query", "Satya Nadella", items)


@pytest.mark.parametrize(("title", "reason"), [
    ("Satya Nadella says he consulted his wife before accepting the CEO job", "personal_note_only"),
    ("Satya Nadella tells employees he let them down in a year-end note", "personal_note_only"),
    ("纳德拉表示，他在接受总裁职位之前征求了家人的意见。", "personal_note_only"),
    ("纳德拉表示，对让员工失望深感抱歉。", "personal_note_only"),
    ("Jamie Dimon compared AI labs to arsonists — Satya Nadella warns of a permanent tax", "multiple_speakers"),
    ("黄仁勋表示芯片供给不足，纳德拉认为算力价格还会下降。", "multiple_speakers"),
])
def test_exclusion_is_audited_without_spending_translation_or_scoring_slots(title, reason):
    data = bundle(title)
    assert not translation_window(data)
    result = filter_one(data, client=object())
    assert not result.items and not result.error
    assert result.verification_audit[0]["decisions"][0]["reason"] == reason


@pytest.mark.parametrize("title", [
    "Satya Nadella says he is sorry and promises a product recall",
    "Satya Nadella tells employees he let them down and will change the succession plan",
    "Satya Nadella says he consulted his family before announcing a share buyback",
    "纳德拉表示，就服务故障向用户道歉并承诺改进恢复流程。",
    "纳德拉表示已向客户致歉，董事会将调查数据泄露事件。",
    "纳德拉表示感谢家人支持，并宣布投资十亿美元建设数据中心。",
    "纳德拉认为黄仁勋对芯片价格的判断过于乐观。",
    "纳德拉呼吁加强监管，降低人工智能的安全风险。",
])
def test_substantive_claim_stays_eligible_even_with_personal_context_or_named_object(title):
    data = bundle(title)
    assert translation_window(data) == data.items


def test_same_source_standalone_statement_replaces_mixed_title_without_splicing():
    data = bundle("黄仁勋表示芯片供给不足，纳德拉认为算力价格还会下降。")
    item = data.items[0]
    separate = "纳德拉表示云计算客户需要审慎规划预算。"
    item.snippet = item.title + "纳德拉在2020年表示将削减预算。" + separate
    assert translation_window(data) == [item]
    assert factual_excerpt(item) == separate
    payloads = []

    def chat(payload, **kwargs):
        payloads.append(payload)
        return SimpleNamespace(text="1: 4")

    result = filter_one(data, client=SimpleNamespace(chat=chat))
    assert len(payloads) == 1 and separate in payloads[0] and "黄仁勋" not in payloads[0]
    assert result.items[0].evidence[0]["excerpt"] == separate
    assert "黄仁勋" not in result.items[0].text


def test_mixed_title_cannot_borrow_another_speakers_sentence_or_an_old_claim():
    data = bundle("黄仁勋表示芯片供给不足，纳德拉认为算力价格还会下降。")
    data.items[0].snippet = "黄仁勋认为芯片成本将上升。纳德拉在2020年表示公司将削减预算。"
    assert not candidate_window(data)


def test_rule_frees_slot_but_cannot_promote_below_threshold():
    data = bundle("纳德拉表示对让员工失望深感抱歉。", "纳德拉预计云计算市场需求会持续增长。")
    calls = []

    def chat(payload, **kwargs):
        calls.append((payload, kwargs["task_extra"]))
        return SimpleNamespace(text="1: 3")

    result = filter_one(data, client=SimpleNamespace(chat=chat), max_items=1)
    assert not result.items and not result.error
    assert len(calls) == 1 and "云计算" in calls[0][0] and "抱歉" not in calls[0][0]
    assert "资本配置" in calls[0][1]


def test_mixed_stock_pitch_cannot_be_published_or_rescued_from_repeated_rss_sentence():
    first = "Warren Buffett Said Pricing Power Is Critical."
    title = first + " These 4 Consumer Stocks Have It. - Yahoo Finance"
    item = bundle(title).items[0]
    data = FigureBundle("巴菲特", "query", "Warren Buffett", [item])
    assert not translation_window(data)
    item.snippet = title
    item.speaker_source_excerpt = first
    assert factual_excerpt(item) == first
    assert not candidate_window(data)
    parsed = _parse_output_result("1: 5", [item], person=data.person, person_en=data.person_en)
    assert parsed.rejected_indexes == {1: "editorial_stock_pitch"}
    result = filter_one(data, client=object())
    assert not result.items and not result.error
    assert result.verification_audit[0]["decisions"][0]["reason"] == "editorial_stock_pitch"


@pytest.mark.parametrize("tail", [
    " These Three Cloud Stocks Could Benefit",
    " Here Are 2 Stocks to Buy Now",
    " Here's Why I Would Buy Shares Today",
    " — Our Top Stock Picks",
])
def test_fresh_business_words_do_not_justify_copying_an_editorial_title(tail):
    first = "Satya Nadella says demand for cloud computing will grow."
    data = bundle(first + tail, "Satya Nadella says demand for storage is falling.")
    data.items[0].snippet = first
    assert translation_window(data) == data.items[1:]


def test_editorial_title_cannot_lend_its_quote_but_independent_business_sentence_survives():
    title = "纳德拉认为投资要有耐心。这三只科技股值得买入。"
    data = bundle(title)
    assert not translation_window(data)
    item = data.items[0]
    separate = "纳德拉表示公司将在明年增加服务器采购支出。"
    item.snippet = title + separate
    assert translation_window(data) == [item]
    assert factual_excerpt(item) == separate


@pytest.mark.parametrize("title", [
    "Satya Nadella says the company will buy back 3 million shares.",
    "Satya Nadella says chip demand is rising. These 3 factories will expand production.",
    "Satya Nadella says “Demand is rising. I think we need more production capacity.”",
    "纳德拉表示将扩大投资。这三家工厂将增加服务器产能。",
    "纳德拉表示，云服务需求仍在增长。我们认为下半年需要增加产能。",
])
def test_operating_updates_and_share_repurchases_are_not_stock_pitches(title):
    data = bundle(title)
    assert translation_window(data) == data.items


@pytest.mark.parametrize("verb", ["agrees", "agreed", "disagrees", "disagreed"])
def test_second_speaker_need_not_be_on_the_watchlist(verb):
    title = (
        "‘Unusual’: Tim Cook said he has never seen such a large price increase "
        f"— Elon Musk {verb}. Protect your savings - Yahoo Finance"
    )
    item = bundle(title).items[0]
    data = FigureBundle("蒂姆·库克", "query", "Tim Cook", [item])
    assert not translation_window(data)
    result = filter_one(data, client=object())
    assert result.verification_audit[0]["decisions"][0]["reason"] == "multiple_speakers"


def test_reference_to_another_person_is_not_a_second_opinion():
    data = bundle("Satya Nadella says he agrees with Elon Musk on the need for AI regulation.")
    assert translation_window(data) == data.items
