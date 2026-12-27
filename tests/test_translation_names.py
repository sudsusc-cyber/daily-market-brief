import pytest

from src.processors.translation_guard import translation_errors
from src.processors.translation_names import _NAMES, person_terms
from src.processors.translator import _instruction


@pytest.mark.parametrize(("english", "chinese"), _NAMES.items())
def test_every_named_hint_passes_the_speaker_guard(english, chinese):
    source = f"{english} says demand is growing."
    assert person_terms(source) == [f"{english}={chinese}"]
    assert not translation_errors(source, f"{chinese}表示需求正在增长。")


def test_hints_follow_only_their_original_row_number():
    prompt = _instruction(["Sam Altman met Sam Altman.", "Lisa Su met Tim Cook."], positions=[8, 12])
    first, second = [line for line in prompt.splitlines() if line.startswith("第")]
    assert first.startswith("第8条") and first.count("Sam Altman=山姆·奥特曼") == 1
    assert second.startswith("第12条") and "Lisa Su=苏姿丰" in second and "Tim Cook=蒂姆·库克" in second
    assert "Altman" not in second and "Tim Cook" not in first and "苏妈" not in prompt


@pytest.mark.parametrize("source", [
    "Alex Altman", "Altman", "Sam Altmann", "Sam Altman-Smith", "XSam Altman", "Peter Buffett",
    "OpenAI chief", "Unknown Author", "Greg Abel", "Hock Tan", "Sam\nAltman", "Jensen Huang2",
    "Sam Altman Jr.", "Sam Altman, Sr.", "Sam Altman III", "SAM ALTMAN",
])
def test_no_surname_inference_or_partial_match(source):
    assert not person_terms(source)


def test_speaker_aliases_do_not_license_name_or_actor_swaps():
    original = "Sam Altman says OpenAI has not approved the plan."
    for speaker in ("山姆·奥特曼", "奥特曼", "Sam Altman"):
        assert not translation_errors(original, f"{speaker}称 OpenAI 尚未批准该计划。")
    for speaker in ("Alex Altman", "Altman"):
        assert translation_errors(original.replace("Sam Altman", speaker), "山姆·奥特曼称 OpenAI 尚未批准该计划。")
    assert translation_errors("Sam Altman says Apple supports Microsoft.", "山姆·奥特曼表示微软支持苹果。")
    assert translation_errors("Sam Altman says demand is growing.", "萨姆·奥尔特曼表示需求正在增长。")


def test_title_with_a_named_speaker_uses_the_same_spelling():
    original = "OpenAI chief Sam Altman calls for stronger AI oversight."
    assert "Sam Altman=山姆·奥特曼" in _instruction([original])
    assert not translation_errors(original, "OpenAI首席执行官山姆·奥特曼呼吁加强AI监管。")
