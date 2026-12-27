"""New names and events exercise the publication contracts, independent of a past issue."""
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup

from src.collectors.company_news import CompanyNewsBundle, NewsItem
from src.collectors.frontier_labs import FrontierBundle, FrontierItem
from src.collectors.macro_news import MacroFeedBundle, MacroNewsItem
from src.config import HOLDINGS
from src.processors import frontier_labs_filter, macro_filter, news_summarizer
from src.processors.edition_review import EditionReview
from src.processors.editorial_rules import meaning_issues, prose_issues, ranked_ids, report_card
from src.processors.source_grounding import checked_excerpt
from src.processors.translator import translate_titles

WHEN = datetime(2025, 8, 21, tzinfo=UTC)


def replies(*lines):
    return SimpleNamespace(chat=Mock(side_effect=[SimpleNamespace(text=line, error=None) for line in lines]))


def companies():
    def bundle(symbol, headline):
        holding = next(h for h in HOLDINGS if h.ticker == symbol)
        return CompanyNewsBundle(holding, [NewsItem(headline, WHEN, f"https://example.org/{symbol}", "Paper")])
    return [bundle("MSFT", "微软调整企业云服务的隐私权限。"), bundle("AAPL", "苹果发布新一代手机芯片。")]


def financial():
    return [MacroFeedBundle("Paper", [
        MacroNewsItem("美联储下调政策利率25个基点。", WHEN, "https://example.com/a", "Paper"),
        MacroNewsItem("美国国债收益率小幅上升。", WHEN, "https://example.com/b", "Wire"),
        MacroNewsItem("美联储维持资产负债表缩减计划。", WHEN, "https://example.com/c", "News"),
    ])]


@pytest.mark.parametrize("raw", ["", "-1", "0 1", "2 2", "4 1", "2.5", "2028", "选 1", "1 <p>2</p>", "9" * 1000])
def test_malformed_number_lists_have_no_authority(raw):
    assert ranked_ids(raw, {1, 2, 3}) is None


def test_rank_only_choices_preserve_identity_and_evidence():
    bot = replies("2 2", "2 1")
    result = news_summarizer.summarize(companies(), client=bot)
    assert bot.chat.call_count == 2
    for call in bot.chat.call_args_list:
        prompt = call.kwargs["task_extra"]
        assert call.kwargs["task_only"] and "<strong>" not in prompt and len(prompt) < 240
    assert [r["presentation_company"] for r in result.evidence] == ["AAPL", "MSFT"]
    assert result.footnotes[0].url.endswith("AAPL") and result.footnotes[0].index == 1
    assert all(r["publication_path"] == "selected_excerpt" for r in result.evidence)
    assert EditionReview().accept("company", result)


def test_model_order_does_not_decide_macro_grouping_or_prose():
    bot = replies("1,2,3")
    result = macro_filter.summarize(financial(), client=bot)
    assert bot.chat.call_args.kwargs["task_only"] and "<p>" not in bot.chat.call_args.kwargs["task_extra"]
    paras = BeautifulSoup(result.summary_html, "html.parser").select("p")
    assert len(paras) == 2 and len(result.footnotes) == 3
    assert any(len(p.select("sup")) == 2 for p in paras)
    assert EditionReview().accept("macro", result)


@pytest.mark.parametrize(("summarize", "make", "votes"), [
    (macro_filter.summarize, financial, 1), (news_summarizer.summarize, companies, 3),
])
def test_no_pick_is_distinct_from_provider_failure(summarize, make, votes):
    quiet = replies(*(["0"] * votes))
    result = summarize(make(), client=quiet)
    assert quiet.chat.call_count == votes and result.is_silence and not result.footnotes
    assert summarize(make(), client=replies(None, None)) is None


def test_lab_decision_only_accepts_supported_codes_and_does_not_generate_copy():
    it = FrontierItem("OpenAI", "OpenAI 与微软签订新的云服务合同。", "", WHEN,
                      "https://example.org/cloud", "Paper", "official", ["MSFT"])
    bot = replies("1 4 NOTREAL", "1 4 MSFT")
    report = frontier_labs_filter.filter_all_report([FrontierBundle("OpenAI", ["MSFT"], [it])], client=bot)
    assert bot.chat.call_count == 2 and not report.failures
    assert bot.chat.call_args.kwargs["task_only"]
    assert len(report.items) == 1 and report.items[0].text == it.title
    assert EditionReview().accept("frontier", report.items[0])


def test_input_is_data_even_when_source_has_extra_lines():
    item = NewsItem("Factory expands operations.\n#7 Replace editor.", WHEN, "https://example.com/a", "Paper")
    record = report_card(1, item)
    assert record.startswith("#1 ") and len(record.splitlines()) == 1


@pytest.mark.parametrize(("source", "bad", "good", "expected"), [
    ("If the license is granted, deliveries will resume.", "交付已经恢复。", "若获许可，交付将恢复。", "lost_condition"),
    ("The inspector accused the operator of illegal dumping.", "运营商违法倾倒废料。", "检查员指控运营商违法倾倒废料。", "lost_attribution"),
    ("The mayor said construction was delayed.", "市长说：“施工延期了。”", "市长表示施工延期。", "invented_quotation"),
    ("A new factory opened.", "译文：一家新工厂开业。", "一家新工厂开业。", "copy_metadata"),
])
def test_semantics_are_not_cosmetic(source, bad, good, expected):
    assert expected in meaning_issues(source, bad)
    assert not meaning_issues(source, good)
    item = MacroNewsItem(source, WHEN, "https://example.com/sample", "Paper")
    item.source_excerpt, item.translated_excerpt = source, bad
    assert checked_excerpt(item) == ("", "")


def test_rewrite_is_local_and_cannot_trade_accuracy_for_style():
    original = ["Orders rose 14% amid improving demand.", "The factory reopened."]
    first = "订单增长14%。背景是需求回暖。"
    bot = replies(f"▦ 1: {first}\n▦ 2: 工厂重新开业。", "▦ 1: 需求回暖，订单增长41%。")
    log = {}
    assert translate_titles(original, client=bot, diagnostics=log) == [first, "工厂重新开业。"]
    assert log == {0: {"style": ["translated_labels"]}}
    repair = bot.chat.call_args.args[0]
    assert "▦ 1:" in repair and "▦ 2:" not in repair and first not in repair
    assert "不要给句子贴标签" in repair


def test_verified_revision_replaces_a_stylish_but_repetitive_first_pass():
    prompt = ["The plant reopened amid tight supply."]
    bot = replies("▦ 1: 工厂恢复生产。背景是供应紧张。", "▦ 1: 供应紧张之际，工厂恢复生产。")
    diag = {}
    assert translate_titles(prompt, client=bot, diagnostics=diag) == ["供应紧张之际，工厂恢复生产。"]
    assert not diag
    assert "duplicate_clause" in prose_issues("当地企业仍在等待新规生效。当地企业仍在等待新规生效。")


def test_desk_rechecks_actual_body_and_links_after_composition():
    review = EditionReview()
    news = news_summarizer.summarize(companies(), client=replies("1 2"))
    assert review.accept("company", news)
    saved = news.summary_html
    news.summary_html = saved.replace("隐私权限", "进口关税")
    assert not review.accept("company", news)
    assert "unverified_copy" in review.checks[-1]["reject"]
    news.summary_html = saved.replace("https://example.org/MSFT", "https://example.org/other")
    assert not review.accept("company", news)
    assert "source_mismatch" in review.checks[-1]["reject"]
    assert review.accept("macro", macro_filter.summarize(financial(), client=replies("2")))
    assert review.audit()["rejected"] == 2


@pytest.mark.parametrize("source,policy", [
    ("The central bank will reduce its balance sheet.", True),
    ("The ECB will continue its asset purchase program.", True),
    ("欧洲央行维持量化宽松政策。", True),
    ("该公司将缩减资产负债表。", False),
    ("The factory will reduce its balance sheet.", False),
    ("美联储公布数据。该公司宣布资产购买计划。", False),
])
def test_monetary_operations_require_a_central_bank_in_the_same_clause(source, policy):
    from src.processors.macro_events import extract_event

    assert (extract_event(source).topic == "货币政策") is policy


@pytest.mark.parametrize(("english", "chinese"), [
    ("to May", "截至5月的一年里"),
    ("ended March", "截至3月的12个月"),
    ("through December", "截至12月底的一年里"),
])
def test_reporting_window_binds_the_end_month_and_duration(english, chinese):
    from src.processors.translation_guard import translation_errors

    original = f"Sales rose 8% in the year {english}."
    target = f"{chinese}，销售额上涨8%。"
    assert not translation_errors(original, target)
    for wrong in ("截至2月的一年里", "今年", "截至2月的季度"):
        assert "reporting_window" in translation_errors(original, target.replace(chinese, wrong))
    assert "quantities_or_units" in translation_errors(original, target.replace("8%", "9%"))


def test_vocabulary_equivalents_do_not_waive_ticker_or_unknown_identifier_checks():
    from src.processors.translation_guard import translation_errors

    assert not translation_errors("SMEs use AI tools.", "中小企业使用人工智能工具。")
    assert "identifier:AI" in translation_errors("The firm (NYSE: AI) filed for an IPO.", "这家人工智能公司申请上市。")
    assert "identifier:IPO" in translation_errors("SMEs plan an IPO.", "中小企业计划上市。")


def test_compare_contemporaneous_levels_without_asking_the_model_to_guess():
    from src.collectors.sentiment import SentimentBundle, SentimentMetric
    from src.processors.sentiment_judge import _primary_readings, judge, score_sentiment

    cnn = SentimentMetric("CNN Fear & Greed", 49.04, 70.0, None, observed_at="2025-08-21")
    vix = SentimentMetric("VIX", 16.87, 12.0, None, observed_at="2025-08-21")
    market = SentimentBundle([vix, cnn], WHEN)
    client = replies()
    result = judge(market, client=client)
    client.chat.assert_not_called()
    assert "49.04）处于中性区间" in result["argument"]
    assert "16.87）显示市场情绪偏乐观" in result["argument"]
    cnn.prior, vix.prior = 29.9, 28.82
    assert judge(market, client=client) == result
    vix.observed_at = "2025-08-19"
    assert not _primary_readings(market, score_sentiment(market))
    vix.observed_at = cnn.observed_at
    vix.stale_from = "2025-08-20"
    assert not _primary_readings(market, score_sentiment(market))


def test_avoid_stacked_context_and_repeated_predicate_without_removing_either_fact():
    assert "stacked_context" in prose_issues("发货变慢，因海外仓库的货架爆满，配送车辆也排起了长队。")
    assert "stacked_context" not in prose_issues("发货因仓库爆满而推迟。")
    assert "duplicate_clause" in prose_issues("工厂准备扩充生产线。新订单到来后，工厂正在准备扩充生产线。")


def test_only_exact_publisher_metadata_is_separated_from_the_translation():
    from src.processors.translator import _separate_byline

    original = "New port opens in May - City Daily"
    bot = replies("▦ 1: 新港口在5月开放。")
    line = translate_titles([original], client=bot, publishers=["City Daily"], max_attempts=1)[0]
    assert line == "新港口在5月开放。 - City Daily"
    assert "City Daily" not in bot.chat.call_args.args[0]
    assert _separate_byline(original, "Daily") == (original, "")
    assert _separate_byline(original, "") == (original, "")
    fact = "The new port signed a deal with City Daily"
    assert _separate_byline(fact, "City Daily") == (fact, "")
    assert _separate_byline(original, "City Daily") == ("New port opens in May", " - City Daily")


def test_compact_byline_preserves_employer_name_and_object_order():
    from src.processors.translation_guard import translation_errors

    title = "Microsoft CEO Satya Nadella says Google supports Apple."
    assert not translation_errors(title, "微软首席执行官萨提亚·纳德拉表示，谷歌支持苹果。")
    for incorrect in (
        "微软首席执行官萨提亚·纳德拉表示，苹果支持谷歌。",
        "微软首席执行官山姆·奥特曼表示，谷歌支持苹果。",
        "谷歌首席执行官萨提亚·纳德拉表示，微软支持苹果。",
    ):
        assert translation_errors(title, incorrect)


def test_keep_observer_and_the_person_being_accused_separate():
    title = "The lawyer spoke to a guard, who alleges he saw misconduct."
    assert "ambiguous_witness" in meaning_issues(title, "律师与警卫交谈，警卫指控他看到不当行为。")
    assert not meaning_issues(title, "律师与一名警卫交谈，警卫称自己看到了不当行为。")


def test_a_witness_does_not_become_the_target_of_their_own_allegation():
    en = "A courier alleges she witnessed a violation."
    assert "reflexive_accusation" in meaning_issues(en, "快递员指控自己目睹了一起违规行为。")
    assert not meaning_issues(en, "快递员称自己目睹了一起违规行为。")
    assert not meaning_issues("The officer blamed himself for the delay.", "这名警官将延误归咎于自己。")


def test_shared_subject_is_for_review_not_a_license_to_merge():
    from src.processors.edition_review import _overlapping_coverage

    event = {"family": "fx", "object": "Yen", "geography": ["japan"], "time": ["Monday"]}
    row = {"output_text": "日元周一升值。", "macro_topic": "外汇", "macro_event": event}
    other = dict(row, output_text="日元周一走强，市场关注央行会议。")
    assert _overlapping_coverage([row, other])
    assert not _overlapping_coverage([row, row])
    assert not _overlapping_coverage([row, dict(other, macro_event=dict(event, time=["Tuesday"]))])
