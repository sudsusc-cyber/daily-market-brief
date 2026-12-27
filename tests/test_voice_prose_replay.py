"""Bound prose must replay exactly without changing a source or history key."""

import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from src.collectors.figures import FigureBundle, FigureMention
from src.processors.editorial_history import EditorialHistory
from src.processors.figure_filter import assign_footnotes, filter_one
from src.processors.news_presentation import PRESENTATION_VERSION, replay_presentation, voice_text
from src.processors.thesis.extractor import _verified_grounding_row
from src.renderer.news_prose import sentence_end
from src.renderer.render import render_email
from src.renderer.text_utils import add_cjk_spacing


def _assert_signed_body(bundle, summary, item):
    html = render_email(signals=[], generated_at=item.published_at, figures=[bundle], figure_summaries=[summary],
                        figure_footnotes=assign_footnotes([summary]))
    quote, = BeautifulSoup(html, "html.parser").select("blockquote")
    credit = quote.find_next_sibling()
    assert credit and credit.get_text(strip=True) == bundle.person
    assert quote.parent.get_text(strip=True).count(bundle.person) == 1
    assert quote.select_one("sup a")["href"] == item.url
    quote.select_one("sup").decompose()
    assert quote.get_text(strip=True) == add_cjk_spacing(sentence_end(summary.items[0].text))
    assert bundle.person not in quote.get_text(strip=True)


@pytest.mark.parametrize(("original", "translation", "v22", "v25", "v26", "required"), [
    (
        "Acme CEO Jane Smith said a broad release of its Atlas model “would have been profitable,” "
        "but the company chose not to release it.",
        "Acme CEO Jane Smith 表示，广泛发布其 Atlas 模型“本可以盈利”，但公司选择不发布该模型。",
        "广泛发布其 Atlas 模型“本可以盈利”，但公司选择不发布该模型。",
        "广泛发布Acme的 Atlas 模型“本可以盈利”，但公司选择不发布该模型。",
        "广泛发布Acme的 Atlas 模型“本可以盈利”，但公司选择不发布该模型。",
        ("Acme", "Atlas", "本可以盈利", "选择不发布"),
    ),
    (
        "Jane Smith says she’s ‘fully back’ and commits to preventing fraud",
        "Jane Smith 表示自己“彻底回来了”，并承诺防止欺诈",
        "自己“彻底回来了”，并承诺防止欺诈",
        "“彻底回来了”，并承诺防止欺诈。",
        "Jane Smith 表示自己“彻底回来了”，并承诺防止欺诈。",
        ("我", "彻底回来了", "承诺防止欺诈"),
    ),
    (
        "Jane Smith Calls It ‘An Important Step for Supply Security’ as Acme Starts Assembling Servers Under Its $2 Billion Commitment",
        "Jane Smith 称这是“保障供应安全的重要一步”，Acme作为履行其20亿美元承诺的一部分，开始组装服务器",
        "这是“保障供应安全的重要一步”，Acme作为履行其20亿美元承诺的一部分，开始组装服务器",
        "Acme开始组装服务器，这是履行其20亿美元承诺的一部分，也是“保障供应安全的重要一步”。",
        "Acme开始组装服务器，这是履行其20亿美元承诺的一部分。Jane Smith 称这是“保障供应安全的重要一步”。",
        ("保障供应安全的重要一步", "Acme", "20亿美元", "组装服务器"),
    ),
    (
        "Jane Smith told Congress that Acme may not sell chips to some customers.",
        "Jane Smith告诉国会，Acme可能不会向部分客户出售芯片。",
        "Jane Smith告诉国会，Acme可能不会向部分客户出售芯片。",
        "向国会表示，Acme可能不会向部分客户出售芯片。",
        "Jane Smith告诉国会，Acme可能不会向部分客户出售芯片。",
        ("Acme", "可能不会", "部分客户", "出售芯片"),
    ),
    (
        "‘This is urgent’: Acme chief Jane Smith calls for stricter AI oversight",
        "“此事紧迫”：Acme负责人Jane Smith呼吁加强对AI的监管",
        "“此事紧迫”：Acme负责人Jane Smith呼吁加强对AI的监管",
        "Acme负责人呼吁加强对AI的监管，称“此事紧迫”。",
        "Acme负责人呼吁加强对AI的监管，称“此事紧迫”。",
        ("此事紧迫", "应加强对AI的监管"),
    ),
    (
        "‘This is urgent’: Acme chief Jane Smith calls for stricter AI oversight",
        "“此事紧迫”：Acme首席执行官Jane Smith呼吁加强对AI的监管",
        "“此事紧迫”：Acme首席执行官Jane Smith呼吁加强对AI的监管",
        "Acme首席执行官呼吁加强对AI的监管，称“此事紧迫”。",
        "Acme首席执行官呼吁加强对AI的监管，称“此事紧迫”。",
        ("此事紧迫", "应加强对AI的监管"),
    ),
])
def test_bound_prose_roundtrip_and_same_history(tmp_path, original, translation, v22, v25, v26, required):
    now = datetime(2026, 12, 22, tzinfo=UTC)
    item = FigureMention(original, "", now, "https://example.com/report", "Source")
    item.source_excerpt = original
    item.translated_excerpt = translation
    bundle = FigureBundle("Jane Smith", "query", "Jane Smith", [item])
    stub = SimpleNamespace(chat=lambda *a, **kw: SimpleNamespace(text="1: 4", error=None))
    summary = filter_one(bundle, client=stub)
    point, = summary.items
    row, = point.evidence
    assert row["presentation_version"] == PRESENTATION_VERSION
    new = point.text
    assert new == row["output_text"] == replay_presentation(translation, dict(row, presentation_version=28))
    assert all(fragment in new for fragment in required)
    assert bundle.person not in new
    assert not any(lead in new for lead in ("CEO", "首席执行官", "负责人", "告诉国会", "向国会表示", "称这是"))
    assert not new.startswith(("表示", "说", "称", "自己", "并承诺"))
    # Reporter paraphrases stay outside the source's short quotations.
    assert re.findall(r"“[^“”]+”", new) == re.findall(r"“[^“”]+”", translation)
    assert point.history_text == row["validated_text"] == translation
    assert row["original_title"] == row["excerpt"] == original
    assert _verified_grounding_row(point, row)
    for version, old in ((22, v22), (25, v25), (26, v26), (27, v26)):
        legacy = dict(row, output_text=old, presentation_version=version)
        assert replay_presentation(translation, legacy) == old
        assert _verified_grounding_row(SimpleNamespace(text=old), legacy)
        if old != new:
            assert not _verified_grounding_row(point, dict(row, presentation_version=version))
    assert replay_presentation(translation, row) == new
    _assert_signed_body(bundle, summary, item)
    history = EditorialHistory(tmp_path / "history.json", now.date())
    history.remember("figures", bundle.person, row["validated_text"])
    assert history.filter_figure(summary).items == []


@pytest.mark.parametrize(("original", "translation", "expected"), [
    ("Nora Lee said she denied approving the deal.",
     "Nora Lee表示，自己否认批准了这笔交易。", "我否认批准了这笔交易。"),
    ("Nora Lee said the board has not approved the deal.",
     "Nora Lee表示，董事会尚未批准这笔交易。", "董事会尚未批准这笔交易。"),
    ("Nora Lee said she has no plans to sell.",
     "Nora Lee表示自己没有出售计划。", "我没有出售计划。"),
    ("Nora Lee said that other shareholders expect her to resign.",
     "Nora Lee称，其他股东预计她将辞职。", "其他股东预计她将辞职。"),
    ("Nora Lee said the plant could be sold.",
     "Nora Lee说，工厂可能出售。", "工厂可能出售。"),
    ('Nora Lee said "The plant could be sold."',
     "Nora Lee说：“工厂可能出售。”", "“工厂可能出售。”"),
])
def test_signed_body_preserves_actor_negation_and_original_quote_boundaries(original, translation, expected):
    item = FigureMention(original, "", datetime(2026, 12, 22, tzinfo=UTC), "https://example.com/board", "Source")
    item.source_excerpt = original
    item.translated_excerpt = translation
    bundle = FigureBundle("Nora Lee", "query", "Nora Lee", [item])
    stub = SimpleNamespace(chat=lambda *a, **kw: SimpleNamespace(text="1: 4", error=None))
    summary = filter_one(bundle, client=stub)
    point, = summary.items
    row, = point.evidence
    assert point.text == expected
    assert point.history_text == row["validated_text"] == translation
    assert row["original_title"] == row["excerpt"] == original
    assert row["output_text"] == replay_presentation(translation, row) == point.text
    assert _verified_grounding_row(point, row)
    _assert_signed_body(bundle, summary, item)


def test_reporter_background_cannot_qualify_a_reaction_but_previous_issues_replay():
    original = "Jane Smith Calls It ‘An Important Step’ as Acme Starts Assembling Servers Under Its $2 Billion Commitment"
    text = "Jane Smith 称这是“重要的一步”，Acme作为履行其20亿美元承诺的一部分，开始组装服务器"
    item = FigureMention(original, "", datetime(2026, 12, 22, tzinfo=UTC), "https://example.com/news", "Source")
    bundle = FigureBundle("Jane Smith", "query", "Jane Smith", [item])
    assert not filter_one(bundle, client=object()).items
    row = {"presentation_speaker": "Jane Smith", "excerpt": original,
           "speaker_attribution": {"person": "Jane Smith", "kind": "named_speech", "excerpt": original}}
    for version, expected in (
        (22, "这是“重要的一步”，Acme作为履行其20亿美元承诺的一部分，开始组装服务器"),
        (25, "Acme开始组装服务器，这是履行其20亿美元承诺的一部分，也是“重要的一步”。"),
        (26, "Acme开始组装服务器，这是履行其20亿美元承诺的一部分。Jane Smith 称这是“重要的一步”。"),
    ):
        assert replay_presentation(text, dict(row, presentation_version=version)) == expected


@pytest.mark.parametrize(("translated", "original"), [
    ("Jane Smith告诉国会，Acme将发布服务器。", "Jane Smith denied she ever spoke to Congress."),
    ("Jane Smith告诉记者公司将停产，但未提及工厂。", "Jane Smith told reporters production will stop."),
    ("Jane Smith称自己研发模型有望降低成本。", "Jane Smith says she’s ‘fully back’ at work."),
    ("Acme CEO Jane Smith 称广泛发布其 Atlas 模型将改变竞争格局。", "Acme CEO Jane Smith said her rival will release its Atlas model."),
    ("“此事紧迫”：Acme负责人Jane Smith呼吁监管。", "‘This is urgent’: the board disagrees as Jane Smith calls for oversight."),
])
def test_ambiguous_or_different_claims_keep_prior_presentation(translated, original):
    binding = {"person": "Jane Smith", "kind": "named_speech", "excerpt": original}
    for version in (26, 27):
        assert voice_text(translated, "Jane Smith", binding=binding, _version=version) == voice_text(
            translated, "Jane Smith", binding=binding, _version=22
        )


def test_unbound_or_mismatched_byline_cannot_remove_speaker():
    body = "Jane Smith告诉国会，Acme可能会推迟上市。"
    binding = {"person": "John Smith", "kind": "named_speech", "excerpt": "Jane Smith told Congress."}
    assert voice_text(body, "Jane Smith", binding=binding) == body
    assert voice_text(body, "Jane Smith") == body


def test_localized_company_and_speaker_keep_the_quote_and_commitment():
    original = "Nvidia CEO Jensen Huang says he’s ‘ready’ and commits to reducing waste"
    text = "英伟达CEO黄仁勋称自己“准备好了”，并承诺减少浪费"
    binding = {"person": "黄仁勋", "kind": "named_speech", "excerpt": original}
    for version in (26, 27):
        assert voice_text(text, "黄仁勋", binding=binding, _version=version) == text + "。"
    displayed = voice_text(text, "黄仁勋", binding=binding)
    assert "准备好了" in displayed and "承诺减少浪费" in displayed
    assert "黄仁勋" not in displayed and "CEO" not in displayed
    assert voice_text(text, "黄仁勋", binding=binding, _version=25) == "“准备好了”，并承诺减少浪费。"
    assert voice_text(text, "黄仁勋", binding=binding, _version=22) == "自己“准备好了”，并承诺减少浪费"


def test_employer_cannot_replace_an_individual_as_warning_source():
    text = "安达银行的Jane Smith警告，贷款需求可能回落。"
    binding = {"person": "Jane Smith", "kind": "named_speech", "excerpt": "Acme’s Jane Smith warns loan demand may fall."}
    for version in (26, 27):
        assert voice_text(text, "Jane Smith", binding=binding, _version=version) == text
    displayed = voice_text(text, "Jane Smith", binding=binding)
    assert "贷款需求可能回落" in displayed and "Jane Smith" not in displayed and "安达银行" not in displayed
