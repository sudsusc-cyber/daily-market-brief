"""Daily comparisons are scoped to verified evidence and comparable issues."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup

from src.collectors.company_news import CompanyNewsBundle, NewsItem
from src.collectors.stocks import StockSignal
from src.config import HOLDINGS
from src.processors.august_intro import incomplete_intro
from src.processors.company_repetition import distinct_rows
from src.processors.edition_review import EditionReview
from src.processors.editorial_history import EditorialHistory
from src.processors.news_presentation import replay_presentation
from src.processors.news_summarizer import summarize
from src.renderer.render import render_email
from src.utils.sentiment_history import compare_sentiment, save_score
from src.utils.signal_history import save_signals, signal_changes

FIRST = date(2025, 7, 4)
NEXT = date(2025, 7, 8)  # US holiday and weekend
NOW = datetime(2025, 7, 8, 7, tzinfo=UTC)


def _signal(edition, price=110):
    holding = next(h for h in HOLDINGS if h.ticker == "MSFT")
    signal = "LUMP_SUM" if price <= 80 else "DCA" if price <= 100 else "NONE"
    return StockSignal(holding, price, 100, 80, price/100-1, price/80-1, signal,
                       observed_at=(edition - timedelta(days=1)).isoformat())


@pytest.mark.parametrize("old,new,label", [
    (110, 100, "新触发"), (110, 70, "新触发"), (100, 80, "转为大额"),
    (80, 81, "转为定投"), (80, 101, "已解除"), (95, 120, "已解除"), (95, 99, None),
])
def test_change_requires_two_delivered_closes(tmp_path, old, new, label):
    current = _signal(NEXT, new)
    assert not signal_changes(tmp_path, NEXT, [current])
    save_signals(tmp_path, FIRST, [_signal(FIRST, old)])
    save_signals(tmp_path, FIRST, [_signal(FIRST, new)])
    changes = signal_changes(tmp_path, NEXT, [current])
    assert changes == ({"MSFT": label} if label else {})
    html = render_email(signals=[current], generated_at=NOW, signal_changes=changes)
    marks = BeautifulSoup(html, "html.parser").select("[data-signal-change]")
    assert [m.get_text(strip=True) for m in marks] == ([label] if label else [])
    assert not signal_changes(tmp_path, NEXT, [replace(current, observed_at="2025-07-03")])
    assert not signal_changes(tmp_path, NEXT, [replace(current, error="unavailable")])
    assert not signal_changes(tmp_path, NEXT + timedelta(days=1), [_signal(NEXT + timedelta(days=1), new)])


def test_unverified_rows_are_not_global_all_clear_or_an_exit(tmp_path):
    error = replace(_signal(NEXT), error="provider private reason", last_close=None)
    save_signals(tmp_path, FIRST, [_signal(FIRST, 75)])
    assert not signal_changes(tmp_path, NEXT, [error])
    save_signals(tmp_path, NEXT, [error])
    later = NEXT + timedelta(days=1)
    assert not signal_changes(tmp_path, later, [_signal(later)])
    assert "暂不判断" in incomplete_intro([error])
    assert "MSFT 定投" in incomplete_intro([error, _signal(NEXT, 90)])
    assert "已核实的 1 项" in incomplete_intro([error, _signal(NEXT)])
    assert incomplete_intro([_signal(NEXT)]) is None
    html = render_email(signals=[error], generated_at=NOW)
    assert "暂不判断" in html and "provider private reason" not in html


def test_changed_strategy_or_broken_cache_cannot_create_signal(tmp_path):
    save_signals(tmp_path, FIRST, [_signal(FIRST, 70)])
    path = tmp_path / "signal_history.json"
    data = json.loads(path.read_text())
    data["signals"]["MSFT"]["dca"] = "250d"
    path.write_text(json.dumps(data))
    assert signal_changes(tmp_path, NEXT, [_signal(NEXT)]) == {}
    path.write_text("broken")
    assert signal_changes(tmp_path, NEXT, [_signal(NEXT)]) == {}


def test_drivers_follow_weighted_scores_not_raw_price_or_indicator_delta(tmp_path):
    before = {"score": 65, "breakdown": [("VIX", 80, 0.4), ("CNN Fear & Greed", 55, 0.6)]}
    after = {"score": 58, "breakdown": [("CNN Fear & Greed", 60, 0.6), ("VIX", 55, 0.4)]}
    save_score(tmp_path, FIRST, before)
    score, text = compare_sentiment(tmp_path, NEXT, after)
    assert score == 65 and "回落 7.0 分" in text and "转入中性" in text
    assert "VIX上升" in text and "CNN" not in text
    assert "持平" in compare_sentiment(tmp_path, NEXT, before)[1]
    assert compare_sentiment(tmp_path, NEXT, {**after, "score": 80}) == (65, None)
    assert compare_sentiment(tmp_path, NEXT, {**after, "coverage": {"stale_metrics": 1}}) == (None, None)
    path = tmp_path / "sentiment_history.json"
    legacy = json.loads(path.read_text())
    del legacy["levels"]
    path.write_text(json.dumps(legacy))
    assert compare_sentiment(tmp_path, NEXT, after) == (65, None)


def _client(*answers):
    return SimpleNamespace(chat=Mock(side_effect=[
        a if isinstance(a, Exception) else SimpleNamespace(text=a, error=None) for a in answers
    ]))


def _row(text, index):
    return {"presentation_companies": ["东岸"], "output_text": text, "url": f"https://example.org/{index}"}


def test_merge_keeps_one_copy_with_two_links_and_checked_evidence():
    holding = next(h for h in HOLDINGS if h.ticker == "MSFT")
    items = [NewsItem(t, NOW, f"https://example.org/{i}", "Daily") for i, t in enumerate(
        ["微软发布新的云计算芯片。", "微软推出新一代云计算芯片。"])]
    client = _client("1 2", '{"ids":[1]}', '{"ids":[]}')
    result = summarize([CompanyNewsBundle(holding, items)], client=client)
    assert len(result.evidence) == 1 and len(result.footnotes) == 2
    assert result.evidence[0]["supporting_sources"][0]["url"] == items[1].url
    assert EditionReview().accept("company", result)
    assert client.chat.call_count == 3


def test_history_filters_one_fact_and_keeps_sibling_with_correct_link(tmp_path):
    history = EditorialHistory(tmp_path / "facts.json", NEXT)
    history.remember("company", "微软", "微软│微软发布新的云计算芯片。 另一条消息。")
    holding = next(h for h in HOLDINGS if h.ticker == "MSFT")
    items = [NewsItem(t, NOW, f"https://example.org/{i}", "Daily") for i, t in enumerate(
        ["微软推出新一代云计算芯片。", "微软调整企业云服务的隐私权限。"])]
    client = _client("1 2", '{"ids":[1]}', '{"ids":[]}')
    result = summarize([CompanyNewsBundle(holding, items)], client=client, history=history)
    assert "芯片" not in result.summary_html and "隐私权限" in result.summary_html
    assert [(f.index, f.url) for f in result.footnotes] == [(1, items[1].url)]
    assert EditionReview().accept("company", result)
    history.capture(result, [])
    assert history.duplicate("company", "微软", result.evidence[0]["output_text"])


@pytest.mark.parametrize("answer", ['{"ids":[1,1]}', '{"ids":[true]}', '{"ids":[3]}',
                                    '{"ids":[1],"text":"替换"}', "0", "", TimeoutError()])
def test_invalid_output_cannot_suppress_evidence(answer):
    rows = [_row("东岸推出商用电池。", 0), _row("东岸推出家用电池。", 1)]
    assert distinct_rows(rows, None, _client(answer, '{"ids":[]}'), []) == rows
    assert distinct_rows(rows, None, _client('{"ids":[1]}', answer), []) == rows


@pytest.mark.parametrize("change", [
    "东岸拟采购51辆巴士。", "东岸取消采购50辆巴士的计划。", "东岸签订合同采购50辆巴士。",
    "东岸拟于2028年采购50辆巴士。", "若审批通过，东岸拟采购50辆巴士。",
])
def test_changed_quantity_stage_condition_or_time_vetoes_a_bad_model(change):
    rows = [_row("东岸拟采购50辆巴士。", 0), _row(change, 1)]
    client = _client('{"ids":[1]}', '{"ids":[]}')
    assert distinct_rows(rows, None, client, []) == rows
    assert not client.chat.called


def test_verified_pronoun_teaser_cleanup_keeps_real_details_and_legacy_display():
    source = "Nora Lee says she uses forecasts to order parts — here is how she does it"
    binding = {"kind": "named_speech", "person": "Nora Lee", "excerpt": source}
    row = dict(presentation_speaker="Nora Lee", speaker_attribution=binding, excerpt=source)
    text = "Nora Lee 表示，她使用预测数据订购零件。以下是她的做法。"
    assert replay_presentation(text, dict(row, presentation_version=31)) == "使用预测数据订购零件。"
    assert "以下是" in replay_presentation(text, dict(row, presentation_version=30))
    detail = text + "每周更新订单。"
    assert "每周更新订单" in replay_presentation(detail, dict(row, presentation_version=31))


@pytest.mark.parametrize("original,revised", [
    ("东岸拟在北区新建仓库。", "东岸拟在南区新建仓库。"),
    ("东岸在法国推出电池。", "东岸在日本推出电池。"),
    ("东岸向海湾供应电池。", "东岸从海湾采购电池。"),
    ("东岸推出企业差旅软件。", "东岸推出面向个人的差旅软件。"),
    ("东岸在2028年占比约34%。", "东岸在2028年占比超过二分之一。"),
    ("东岸在2028年占比约34%。", "东岸在2028年占比不到三分之一。"),
    ("东岸在2028年占比约5%。", "东岸在2028年占比超过三分之一。"),
    ("东岸在2028年占比约三分之一。", "东岸在2028年占比约四分之一。"),
])
def test_material_change_vetoes_model_even_when_words_overlap(original, revised):
    rows = [_row(original, 0), _row(revised, 1)]
    client = _client('{"ids":[1]}', '{"ids":[]}')
    assert distinct_rows(rows, None, client, []) == rows
    assert not client.chat.called


def test_compatible_rounded_share_needs_both_model_checks():
    rows = [_row("东岸在2028年占比约34%。", 0), _row("东岸在2028年占比超过三分之一。", 1)]
    assert distinct_rows(rows, None, _client('{"ids":[1]}', '{"ids":[1]}'), []) == rows
    assert len(distinct_rows(rows, None, _client('{"ids":[1]}', '{"ids":[]}'), [])) == 1


def test_targeted_retry_preserves_baseline_and_only_echoes_source_literals():
    from src.processors.translator import _instruction, _repair_context

    source = "OpenAI's annual sales rose 2.7% year over year."
    previous = {"errors": ["entity:OpenAI", "quantities_or_units", "entity:Unverified", "year_over_year"],
                "candidate": "Unverified 的销售额增长 5%。"}
    localized = _instruction([source])
    assert "同比" in localized and "百分比" in localized
    retry = _repair_context(previous, source)
    assert "2.7%" in retry and "OpenAI" in retry and "同比" in retry
    assert "5%" not in retry and "Unverified" not in retry


def test_byline_preserves_another_person_and_their_action():
    source = "Nora Lee says her colleague uses forecasts to order parts"
    binding = {"kind": "named_speech", "person": "Nora Lee", "excerpt": source}
    row = dict(presentation_speaker="Nora Lee", speaker_attribution=binding, excerpt=source)
    text = "Nora Lee 表示，她的同事使用预测数据订购零件。"
    assert replay_presentation(text, dict(row, presentation_version=31)) == "她的同事使用预测数据订购零件。"


@pytest.mark.parametrize("frame", ["他", "该人士", "这位人士"])
def test_verified_subject_variants_use_the_same_signed_prose(frame):
    source = "Alex Green says he uses forecasts to order parts"
    binding = {"kind": "named_speech", "person": "Alex Green", "excerpt": source}
    row = dict(presentation_speaker="Alex Green", speaker_attribution=binding, excerpt=source)
    for text in [f"{frame}表示，使用预测数据订购零件。", f"{frame}使用预测数据订购零件。"]:
        assert replay_presentation(text, dict(row, presentation_version=31)) == "使用预测数据订购零件。"


def test_reflexive_after_a_verified_possessive_is_not_a_reporter():
    source = "Alex Green says his ouster felt sudden."
    binding = {"kind": "named_speech", "person": "Alex Green", "excerpt": source}
    row = dict(presentation_speaker="Alex Green", speaker_attribution=binding, excerpt=source)
    text = "Alex Green 说，自己被迫离职时感觉很突然。"
    assert replay_presentation(text, dict(row, presentation_version=31)) == "被迫离职时感觉很突然。"


def test_only_an_independent_followup_may_omit_a_verified_old_first_sentence(tmp_path):
    history = EditorialHistory(tmp_path / "facts.json", NEXT)
    first = "微软宣布新建数据中心。"
    history.remember("company", "微软", first)
    base = dict(presentation_companies=["微软"], presentation_company="MSFT", presentation_version=31,
                url="https://example.org/1")
    for update, split in [("微软发布新的客户管理软件。", True), ("微软宣布取消上述计划。", False),
                          ("该项目已暂停。", False), ("下一步将另行公告。", False)]:
        full = first + update
        row = dict(base, output_text=replay_presentation(full, base))
        result, = distinct_rows([row], history, _client('{"ids":[]}'), [])
        assert result["output_text"] == (update if split else row["output_text"])
        assert replay_presentation(full, result) == result["output_text"]
        assert "company_repeated_prefix" not in row
