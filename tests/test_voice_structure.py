"""人物正文与署名可分开呈现，已核验的原句、历史键和旧版成稿仍可复核。"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from src.collectors.figures import FigureBundle, FigureMention
from src.processors.figure_filter import filter_one
from src.processors.news_presentation import (
    PRESENTATION_VERSION,
    company_body,
    replay_presentation,
    voice_text,
)
from src.processors.thesis.extractor import _verified_grounding_row


def _display(person, original, text, *, version):
    binding = {"person": person, "kind": "named_speech", "excerpt": original}
    return voice_text(text, person, binding=binding, _version=version)


@pytest.mark.parametrize(("person", "source", "sentence"), [
    ("Maya Patel", "Maya Patel said she plans to leave the board in June.",
     "Maya Patel表示计划于6月辞去董事职务"),
    ("Nora Lee", "Nora Lee said that she would keep holding government bonds.",
     "Nora Lee表示继续持有国债"),
    ("陈明", "陈明告诉股东，将在年底前退还补贴。", "陈明告诉股东，将在年底前退还补贴"),
    ("Liam Cole", "Liam Cole believes the treatment is effective.",
     "Liam Cole认为这种疗法有效"),
    ("周岚", "周岚将削减运力视为最后的选择。", "周岚将削减运力视为最后的选择"),
    ("Maya Patel", "Maya Patel expects borrowing costs to fall.",
     "南岸银行CFO Maya Patel预计借贷成本将下降"),
    ("陈明", "陈明对记者表示，尚未决定是否投资。", "陈明对记者表示，尚未决定是否投资"),
    ("Liam Cole", "Liam Cole said drug sales could rise if trials succeed.",
     "Liam Cole表示，如果试验成功，药品销售额可能上升"),
    ("周岚", "周岚表示，只有运价回升才会重启航线。", "周岚表示，只有运价回升才会重启航线"),
    ("Maya Patel", "Maya Patel said the bank might not increase lending.",
     "Maya Patel表示，银行可能不会增加贷款"),
])
@pytest.mark.parametrize("version", [26, 27])
def test_historical_indirect_speech_keeps_subject_action_and_scope(person, source, sentence, version):
    assert _display(person, source, sentence, version=version) == sentence + "。"
    assert _display(person, source, sentence + "。", version=version) == sentence + "。"


def test_surname_depends_on_same_source_identity():
    text = "Patel警告借贷成本可能继续上升"
    binding = {"person": "Maya Patel", "kind": "resolved_surname", "full_name": "Maya Patel",
               "excerpt": "Patel warns borrowing costs could rise further."}
    for version in (26, 27):
        assert voice_text(text, "Maya Patel", binding=binding, _version=version) == text + "。"
    assert voice_text(text, "Anil Patel", binding=binding) == text
    assert voice_text(text, "Maya Patel") == text


@pytest.mark.parametrize(("person", "source", "text"), [
    ("Jane Smith", "Jane Smith calls it ‘important’ as Acme considers expanding production.",
     "Jane Smith称这是“重要的一步”，Acme或将开始生产。"),
    ("Nora Lee", "Nora Lee calls it ‘a milestone’ as Atlas opens its first clinic.",
     "Nora Lee称这是“一个里程碑”。Atlas开设了首家诊所。"),
    ("陈明", "陈明告诉股东，公司可能不会派息。", "陈明告诉股东，公司可能不会派息。"),
    ("周岚", "周岚表示自己“回来了”，并承诺恢复航线。", "周岚表示自己“回来了”，并承诺恢复航线。"),
])
@pytest.mark.parametrize("version", [26, 27])
def test_historical_quote_and_followup_have_an_explicit_speaker(person, source, text, version):
    assert _display(person, source, text, version=version) == text


@pytest.mark.parametrize(("ticker", "name", "suffix"), [
    ("MA", "万事达", "卡（MA）正面临消费者诉讼。"),
    ("MA", "万事达", "卡 SpendingPulse™ 显示零售额增长。"),
    ("MSFT", "微软", "云服务部门计划调整收费。"),
    ("AXP", "运通", "银行宣布下调利率。"),
    ("GOOG", "Google", " Cloud 推出新一代芯片。"),
    ("AAPL", "苹果", "公司发布新一代手机。"),
])
def test_do_not_split_longer_company_or_product_name(ticker, name, suffix):
    text = name + suffix
    row = {"presentation_company": ticker, "presentation_version": 26}
    assert company_body(text, ticker) == replay_presentation(text, row) == text
    assert replay_presentation(text, dict(row, presentation_version=25)) == suffix.strip()


@pytest.mark.parametrize(("ticker", "name"), [("MA", "万事达"), ("AAPL", "苹果"), ("GOOG", "Google")])
def test_exact_issuer_before_predicate_can_still_be_elided(ticker, name):
    assert company_body(name + "宣布调整收费标准。", ticker) == "宣布调整收费标准。"


@pytest.mark.parametrize(("original", "text", "expected"), [
    ('Nora Lee said, "We have no plans to sell."', "Nora Lee说：“我们没有出售计划。”", "“我们没有出售计划。”"),
    ('Nora Lee said, "I have no plans to sell."', "Nora Lee表示自己没有出售计划", "Nora Lee表示自己没有出售计划。"),
    ("Nora Lee said the plant could be sold.", "Nora Lee说：“工厂可能出售。”", "Nora Lee说，工厂可能出售。"),
    ("Nora Lee said she has no plans to sell.", "Nora Lee表示自己没有出售计划", "Nora Lee表示自己没有出售计划。"),
    ("Nora Lee said capacity is ‘tight’ but stopped short of forecasting shortages.",
     "Nora Lee表示产能“紧张”，但没有预测会出现短缺", "Nora Lee表示产能“紧张”，但没有预测会出现短缺。"),
    ("Nora Lee said, “We are ready,” if the regulator agrees.",
     "Nora Lee说，如果监管机构同意，“我们已经准备好了”", "Nora Lee说，如果监管机构同意，“我们已经准备好了”"),
    ("Nora Lee said inventories are sufficient.", "Nora Lee表示，库存是充足的。", "库存是充足的。"),
])
@pytest.mark.parametrize("version", [26, 27])
def test_historical_quote_boundaries_and_person(original, text, expected, version):
    assert _display("Nora Lee", original, text, version=version) == expected


def test_only_a_direct_quote_in_the_source_can_be_a_whole_quoted_statement():
    text = "Nora Lee说：“工厂可能出售。”"
    binding = {"person": "Nora Lee", "kind": "named_speech", "excerpt": "Nora Lee said the plant could be sold."}
    assert voice_text(text, "Nora Lee", binding=binding) == "工厂可能出售。"
    direct = dict(binding, excerpt='Nora Lee said "The plant could be sold."')
    assert voice_text(text, "Nora Lee", binding=direct) == "“工厂可能出售。”"


def test_scored_voice_keeps_immutable_evidence_and_versioned_history():
    original = "Nora Lee said the bank could delay expansion if rates rise."
    translation = "Nora Lee表示，如果利率上升，银行可能推迟扩张。"
    item = FigureMention(original, "", datetime(2026, 11, 3, tzinfo=UTC), "https://example.com/news", "Source")
    item.source_excerpt = original
    item.translated_excerpt = translation
    bundle = FigureBundle("Nora Lee", "query", "Nora Lee", [item])
    stub = SimpleNamespace(chat=lambda *a, **kw: SimpleNamespace(text="1: 4", error=None))
    point, = filter_one(bundle, client=stub).items
    row, = point.evidence
    assert row["presentation_version"] == PRESENTATION_VERSION
    assert point.history_text == row["validated_text"] == translation
    assert row["excerpt"] == original
    statement = "如果利率上升，银行可能推迟扩张。"
    assert point.text == row["output_text"] == replay_presentation(translation, row) == statement
    assert _verified_grounding_row(point, row)
    old = dict(row, presentation_version=25, output_text=statement)
    assert replay_presentation(translation, old) == statement
    assert _verified_grounding_row(SimpleNamespace(text=statement), old)
    for version in (26, 27):
        reported = dict(row, presentation_version=version, output_text=translation)
        archived = SimpleNamespace(text=translation)
        assert archived.text == replay_presentation(translation, reported) == translation
        assert _verified_grounding_row(archived, reported)
        assert not _verified_grounding_row(archived, dict(reported, presentation_version=25))
        assert not _verified_grounding_row(point, dict(row, presentation_version=version))


def test_followup_action_needs_an_actor_even_after_a_partial_quote():
    source = "‘Urgent’: Nora Lee calls for an investigation."
    statement = "Nora Lee称情况“紧急”，呼吁展开调查。"
    binding = {"kind": "named_speech", "person": "Nora Lee", "excerpt": source}
    assert voice_text(statement, "Nora Lee", binding=binding) == "情况“紧急”，应展开调查。"
    assert voice_text(statement, "Nora Lee", binding=binding, _version=27) == statement
    assert voice_text(statement, "Nora Lee", binding=binding, _version=26) == "情况“紧急”，呼吁展开调查。"
