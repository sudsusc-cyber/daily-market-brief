"""Exercise the active introduction path without a provider or a market feed."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from src.processors.august_intro import intro_errors, write_intro
from src.processors.editorial_history import EditorialHistory

DAY = date(2026, 10, 14)
GOOD = "一笔生意写进账本，只需落下一行字。让顾客愿意再次推门进来，却要靠许多看不见的功夫。"
OTHER = "店开得越多，掌柜越难听清柜台前的声音。顾客没有说出口的那句话，账本上又从何找起？"


def signal(kind="NONE", error=None):
    return SimpleNamespace(signal=kind, error=error, holding=SimpleNamespace(ticker="ACME"), last_close=801.17)


class Client:
    def __init__(self, *answers):
        self.calls = []
        self.answers = iter(answers)

    def chat(self, prompt, **options):
        self.calls.append((prompt, options))
        result = next(self.answers)
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(text=result)


def test_angle_tracks_the_real_group_without_disclosing_specific_signals():
    prompts = []
    for states in ([signal()], [signal("DCA")], [signal("DCA"), signal("LUMP_SUM")],
                   [signal("LUMP_SUM"), signal(error="offline failure")]):
        client = Client(GOOD)
        assert write_intro(states, client=client) == GOOD
        (payload, options), = client.calls
        assert options["task_only"] and not options["thinking"]
        assert "哲学韵味" in options["task_extra"]
        assert not any(key in payload for key in ("ACME", "801.17", "DCA", "LUMP_SUM", "offline failure"))
        prompts.append(payload)
    assert len(set(prompts)) == 4
    assert "全貌" in prompts[-1]


@pytest.mark.parametrize(("draft", "reason", "repair"), [
    ("据报道，几家企业的季度利润已经翻倍。", "unsupported_claim", "具体事实"),
    ("顾客的脚步从不说谎，持仓都已跌破均线。", "unsupported_claim", "具体事实"),
    ("所有公司的盈利都在增加，需求还会继续旺盛。", "unsupported_claim", "具体事实"),
    ("企业已获批在北美新建六座生产基地。", "unsupported_claim", "具体事实"),
    ("微软的客户仍在增加，订单也会接踵而至。", "unsupported_claim", "具体事实"),
    ("好生意不常打折，建议立即加仓。", "trade_call", "操作指示"),
    ("企业只要经得起风浪，投资便能稳赚。", "trade_call", "操作指示"),
    ("现在正是布局好公司的难得机会。", "trade_call", "操作指示"),
    ("耐心是时间的朋友，静水流深，方得始终。", "generic", "具体细节"),
    ("从客户愿意回来，到企业能留住信用，", "form", "收尾"),
    ("价格涨了百分之三，企业就更值钱了吗？", "unsupported_claim", "具体事实"),
    ("企业盈利提高了15%，值得期待。", "form", "数字"),
    ("企业总有许多事情无法看清。" * 17, "form", "收尾"),
    ("企业为何存在？\n这里有一个回答。", "form", "收尾"),
    ("一笔账值得再看，一笔账值得再看。", "repeat", "换一个开头"),
])
def test_targeted_retry_never_republishes_rejected_text(draft, reason, repair):
    assert reason in intro_errors(draft)
    model = Client(draft, OTHER)
    assert write_intro([signal()], client=model) == OTHER
    assert len(model.calls) == 2 and repair in model.calls[1][0]
    assert draft not in model.calls[1][0]


def test_published_intro_repetition_compares_prose_and_does_not_commit_drafts(tmp_path):
    history = EditorialHistory(tmp_path / "history.json", DAY)
    history.remember("holdings_intro", "", GOOD)
    history.commit()
    before = history.path.read_bytes()
    history.today += timedelta(days=14)
    near = GOOD.replace("一笔生意", "一件买卖").replace("推门", "走")
    assert intro_errors(near, history=history) == ["repeat"]
    model = Client(near, OTHER)
    assert write_intro([signal()], client=model, history=history) == OTHER
    assert "换一个开头" in model.calls[1][0]
    assert all(GOOD not in prompt for prompt, _ in model.calls)
    assert history.path.read_bytes() == before and len(history.rows) == 1
    history.today += timedelta(days=1)
    assert not intro_errors(GOOD, history=history)


@pytest.mark.parametrize("history", [None, object(), SimpleNamespace(today=None),
    SimpleNamespace(today=DAY, rows=None), SimpleNamespace(today=DAY, rows=[None, {}, {"section": "holdings_intro"}])])
def test_missing_history_and_unrelated_tags_are_safe(history):
    assert write_intro([signal()], client=Client(GOOD), history=history) == GOOD


def test_no_signals_no_request_and_unusable_model_answers_never_get_cut_to_fit():
    client = Client(TimeoutError("offline"), "不完整的经营判断" * 40)
    assert write_intro([], client=client) is None
    assert not client.calls
    assert write_intro([signal()], client=client) is None
    assert len(client.calls) == 2


@pytest.mark.parametrize(("draft", "reason"), [
    ("我在车间听经理说，所有的订单都得看客户的脸色。", "anecdote"),
    ("有位客户问起交货的日子，经理说要等货款入账。", "anecdote"),
    ("有一家企业靠维修起家，后来改做了设备。", "anecdote"),
    ("经营之道，非独在眼前的利润，亦在长远之计。", "register"),
    ("余谓客户愿意续约，乃产品可用之故。", "register"),
    ("真正的生意不在一时得失，而在细水长流。", "register"),
])
def test_avoid_invented_scenes_and_aphorisms(draft, reason):
    question = "新客户试用时很热情。等到要自己付费时，还有多少人愿意续约？"
    model = Client(draft, question)
    assert reason in intro_errors(draft)
    assert write_intro([signal()], client=model) == question
    assert "现代汉语" in model.calls[0][1]["task_extra"]
    assert ("虚构" if reason == "anecdote" else "现代口语") in model.calls[1][0]


def test_different_words_do_not_rescue_the_same_shop_scene():
    history = SimpleNamespace(today=DAY, rows=[
        {"date": DAY.isoformat(), "section": "holdings_intro", "text": "小店的顾客为什么总愿意回来？"}
    ])
    assert intro_errors("掌柜站在柜台前，能从账本看出多少顾客是第一次来吗？", history=history) == ["repeat"]
    assert not intro_errors("客户的订单少了，怎么分清是推迟交货，还是换了供应商？", history=history)


def test_questions_should_not_end_with_an_empty_request_for_feedback():
    question = "老客户下单减少，是换了供应商还是推迟采购？"
    assert not intro_errors(question)
    assert "generic" in intro_errors(question + "你会怎么看？")


def test_intro_fallback_is_subject_to_the_same_business_prose_checks():
    from datetime import UTC, datetime

    from src.processors.august_intro import fallback_question

    for status in [signal(), signal("DCA"), signal("LUMP_SUM"), signal(error="timeout")]:
        for day in range(1, 5):
            text = fallback_question([status], datetime(2025, 10, day, tzinfo=UTC))
            assert not intro_errors(text), text


def test_consecutive_days_cannot_reuse_questionnaire_shell(tmp_path):
    history = EditorialHistory(tmp_path / "history.json", DAY)
    history.remember("holdings_intro", "", "如果维修费用上涨，客户会更换设备吗？")
    history.today += timedelta(days=1)
    assert "repeat" in intro_errors("如果产品功能相似，企业会如何选择供应商？", history=history)
    assert "generic" in intro_errors("你在店里卖出的产品有多少会被退回？")
    assert not intro_errors("采购价之外，还得算上换一条生产线所花的时间。", history=history)
