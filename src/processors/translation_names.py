"""Full names used by both the per-row glossary and the speaker check."""

import re

from src.collectors.figures import FIGURES
from src.processors.speaker_attribution import _LOCAL_NAMES

# Display labels can be nicknames or surnames. Only the existing formal
# spellings, transliterated full names and verified Chinese names qualify.
_NAMES = {
    english: _LOCAL_NAMES.get(label, label)
    for label, _, _, english in FIGURES
    if " " in english and (label in _LOCAL_NAMES or "·" in label or label in {"黄仁勋", "魏哲家", "但斌"})
}
FULL_IDENTITIES = {name.casefold(): english for english, cn in _NAMES.items() for name in (english, cn)}
ENGLISH_PATTERN = "(?:" + "|".join(map(re.escape, _NAMES)) + ")"
_FULL = re.compile(
    r"(?<![\w·'’\-])" + ENGLISH_PATTERN + r"(?![\w·\-]|['’](?!s\b)|,?\s+(?:Jr|Sr|II|III|IV)\b)",
    re.ASCII,
)


def person_terms(text: str) -> list[str]:
    """Never supply a search alias, a surname expansion or names from another row."""
    names = dict.fromkeys(FULL_IDENTITIES[m[0].casefold()] for m in _FULL.finditer(text))
    return [f"{name}={_NAMES[name]}" for name in names]
