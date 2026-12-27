"""Display-only cleanup must be reproducible from a bound, immutable source."""

import pytest

from src.processors.news_presentation import (
    PRESENTATION_VERSION,
    present,
    replay_presentation,
    voice_text,
)


@pytest.mark.parametrize(("source", "label"), [
    ("New York Post", "纽约邮报"),
    ("The New York Times", "纽约时报"),
    ("WSJ", "华尔街日报"),
    ("Financial Times", "金融时报"),
    ("The Guardian", "卫报"),
])
def test_localized_credit_matches_original_source_and_replays(source, label):
    original = f"Jane Smith warns about rising costs - {source}"
    text = f"Jane Smith警告，成本可能上升——《{label}》"
    output = present(text, source_name=source, original_text=original)
    assert output.text == "Jane Smith警告，成本可能上升"
    assert "publisher_tail_from_source" in output.operations
    row = {"source_name": source, "excerpt": original, "presentation_version": PRESENTATION_VERSION}
    assert replay_presentation(text, row) == output.text
    assert replay_presentation(text, dict(row, presentation_version=23)) == text


@pytest.mark.parametrize(("source", "original", "text"), [
    ("New York Post", "A report about costs", "成本仍在上升——《纽约邮报》"),
    ("New York Post", "A report about costs - New York Post", "成本仍在上升——《纽约时报》"),
    ("New York Post", "A report about costs - New York Post", "成本仍在上升——华尔街日报"),
    ("New York Post", "A report about costs - The New York Times", "成本仍在上升——《纽约邮报》"),
    ("The Guardian", "An interview with The Guardian - The Guardian", "他接受了《卫报》采访"),
    ("New York Post", "A reference — New York Post - New York Post", "他提到一家媒体——《纽约邮报》"),
])
def test_no_cross_media_deletion_or_loss_of_prose(source, original, text):
    assert present(text, source_name=source, original_text=original).text == text


def test_localized_name_only_elided_with_bound_original_and_same_issuer():
    original = "Anthropic (ANT:NASDAQ) CEO Dario Amodei said a release of its Atlas model would take time."
    text = "Anthropic（ANT:NASDAQ）CEO达里奥·阿莫代伊表示，发布其Atlas模型需要时间。"
    speaker = "Dario Amodei"
    binding = {"person": speaker, "kind": "named_speech", "excerpt": original}
    row = {"excerpt": original, "presentation_version": PRESENTATION_VERSION,
           "speaker_attribution": binding, "presentation_speaker": speaker}
    assert replay_presentation(text, row) == "发布Anthropic的Atlas模型需要时间。"
    assert replay_presentation(text, dict(row, presentation_version=23)) == text.replace("（ANT:NASDAQ）", "")
    display = present(text, original_text=original).text
    assert display.startswith("Anthropic CEO")
    assert voice_text(display, speaker) == display
    assert voice_text(display, speaker, binding=dict(binding, person="Jane Smith")) == display
    assert voice_text(display, speaker, binding=dict(binding, excerpt="Jane Smith said it.")) == display


@pytest.mark.parametrize("listing", ["(NYSE:ACME)", "（ACME:NYSE）"])
def test_listing_gap_is_limited_to_adjacent_roles(listing):
    assert present(f"Acme{listing}CFO表示利润增长。").text == "Acme CFO表示利润增长。"
    assert present(f"Acme{listing}利润增长。").text == "Acme利润增长。"


def test_call_then_quote_preserves_issuer_and_title_only_if_bound():
    from src.processors.news_presentation import voice_text

    source = "‘This is urgent’: Acme chief Jane Smith calls for greater oversight."
    binding = {"person": "Jane Smith", "kind": "named_speech", "excerpt": source}
    text = "Acme首席执行官Jane Smith呼吁加强监管，称“此事紧迫”"
    assert voice_text(text, "Jane Smith", binding=binding) == "应加强监管，“此事紧迫”"
    assert voice_text(text, "Jane Smith", binding=binding, _version=27) == "Acme首席执行官呼吁加强监管，称“此事紧迫”。"
    assert voice_text(text, "Jane Smith", binding=binding, _version=23) == text
    assert voice_text(text, "Jane Smith", binding=dict(binding, excerpt="A different story.")) == text


def test_full_names_touching_chinese_are_not_lost_or_guessed():
    from src.processors.news_presentation import present

    original = "Chase's Jamie Dimon warns credit losses could rise"
    raw = "Chase的Jamie Dimon警告，信贷损失可能上升"
    assert present(raw, original_text=original).text == "大通银行的杰米·戴蒙警告，信贷损失可能上升"
    assert present(raw, original_text=original, _version=23).text == raw
    assert present(raw, original_text="A bank CEO warns credit losses could rise.").text == raw
    unrelated = "市场称Jamie Dimond提出警告"
    assert present(unrelated, original_text=original).text == unrelated
    other = "JPMorgan Chase的Jamie Dimon预计成本将上升。"
    assert present(other, original_text="JPMorgan " + original).text.startswith("JPMorgan Chase的")
