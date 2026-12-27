"""署名只移除发言框架，呼吁的对象、疑问语气、旧版回放必须保留。"""

from types import SimpleNamespace

import pytest

from src.processors.news_presentation import PRESENTATION_VERSION, replay_presentation
from src.processors.signed_voice import signed_text, unresolved_credit
from src.renderer.render import _voice_body


@pytest.mark.parametrize(("report", "expected"), [
    ("周芮呼吁政府提供帮助。", "政府应提供帮助。"),
    ("周芮表示风险增加，并呼吁联邦政府提供支持。", "风险增加，联邦政府应提供支持。"),
    ("周芮表示风险增加。她敦促监管机构尽快采取措施。", "风险增加。监管机构应尽快采取措施。"),
    ("周芮呼吁各地银行不要轻易抽贷。", "各地银行不要轻易抽贷。"),
    ("周芮呼吁监管机构应公开调查结果。", "监管机构应公开调查结果。"),
    ("周芮指出，问题紧迫，还呼吁各国政府必须采取行动。", "问题紧迫，各国政府必须采取行动。"),
    ("周芮谈及成本时呼吁企业降低费用。", "关于成本，企业应降低费用。"),
    ("周芮呼吁加强政府监管。", "应加强政府监管。"),
    ("周芮呼吁向企业提供融资。", "应向企业提供融资。"),
    ("周芮呼吁，随着风险上升，应让用户更早获取工具。", "随着风险上升，应让用户更早获取工具。"),
    ("周芮呼吁提供政府支持。", "应提供政府支持。"),
    ("“情况紧迫”：周芮呼吁政府采取措施。", "“情况紧迫”。政府应采取措施。"),
])
def test_request_subject_and_predicate(report, expected):
    assert signed_text(report, "周芮") == expected
    assert not unresolved_credit(expected, "周芮")
    assert signed_text(expected, "周芮") == expected


def _row(source, version):
    return {
        "presentation_speaker": "周芮",
        "presentation_version": version,
        "excerpt": source,
        "speaker_attribution": {
            "kind": "named_speech",
            "person": "周芮",
            "person_en": "Rae Zhou",
            "excerpt": source,
        },
    }


def test_named_question_before_request_and_replay():
    source = "'Is security improving?' Acme CEO Rae Zhou calls for security experts to get cheaper tools"
    text = "企业首席执行官周芮问道，安全性是否有所改善。她呼吁网络安全专家以更低成本获得工具。"
    row = _row(source, PRESENTATION_VERSION)
    display = replay_presentation(text, row)
    assert display == "安全性是否有所改善？网络安全专家应以更低成本获得工具。"
    assert not unresolved_credit(display, "周芮")
    legacy = _row(source, 29)
    archived = replay_presentation(text, legacy)
    assert archived == "企业首席执行官周芮问道，安全性是否有所改善。应网络安全专家以更低成本获得工具。"
    point = SimpleNamespace(text=archived, evidence=[legacy])
    assert _voice_body(point, SimpleNamespace(person="周芮")) == archived


@pytest.mark.parametrize(("source", "text"), [
    ("Rae Zhou asks if demand is falling.", "王明问道，需求是否下降？"),
    ("Rae Zhou asks if demand is falling.", "董事长问道，需求是否下降？"),
    ("Rae Zhou asks if demand is falling.", "记者向周芮问道，需求是否下降？"),
    ("Rae Zhou answers a question from John Smith.", "周芮问道，需求是否下降？"),
    ("'Is demand falling?' Rae Zhou replies that it is not.", "周芮问道，需求是否下降？"),
])
def test_non_speaker_or_unsupported_question_is_never_reassigned(source, text):
    displayed = replay_presentation(text, _row(source, PRESENTATION_VERSION))
    assert "问道" in displayed
    assert unresolved_credit(displayed, "周芮")


@pytest.mark.parametrize("speaker", ["王明", "另一家银行的总裁"])
def test_third_party_appeal_remains_unpublishable(speaker):
    body = signed_text(f"周芮说，{speaker}呼吁银行提供帮助。", "周芮")
    assert body == f"{speaker}呼吁银行提供帮助。"
    assert unresolved_credit(body, "周芮")
