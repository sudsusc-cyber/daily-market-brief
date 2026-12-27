"""Narrow checks for new assertions introduced while translating headlines."""

import re

_REMARKS = r"(?:comments?|remarks?|statements?|slurs?|jokes?)"
_HEARD = re.compile(r"\b(?:over)?heard\s+([^.;!?\n]{0,95}?)\b" + _REMARKS + r"\b", re.I)
_EXPLICIT = re.compile(
    r"\b(?:him|her|them|his|their|you|your|my|our|that|from|by|said|say|saying|make|making|utter|uttering)\b"
    r"|['’]s\b", re.I,
)
_SPEAKER = r"(?:他|她|其|当事人|对方|该(?:CEO|高管|经理|负责人)|[A-Z][a-z]+(?: [A-Z][a-z]+){0,2}|[一-鿿]{1,6}·[一-鿿]{1,6})"
_SPEAKER_ADDED = re.compile(
    r"(?:听见|听到|听过)过?\s*(?:(?:" + _SPEAKER + r"|[一-鿿]{2,5})"
    r"\s*(?:曾经?|亲自|所)?(?:说|讲|发表|作出|发出|使用)|" + _SPEAKER
    + r"\s*的[^,;，。；]{0,30}(?:言论|评论|话语|发言|说法))"
)
_SOURCE_AFTER = re.compile(
    r"\s+(?:(?:made|uttered|delivered|spoken)\s+)?(?:by|from)\b"
    r"|\s+(?:(?:that|which)\s+)?(?:[\w.-]+\s+){1,5}(?:made|said|uttered|delivered|spoke)\b", re.I,
)
_SOURCE_CONTEXT = re.compile(
    r"\b(?:made|uttered|delivered)\s+(?:the|those|these|such)\s+(?:\w+\s+){0,4}" + _REMARKS + r"\b"
    r"|\b" + _REMARKS + r"\s+(?:were\s+)?(?:made|uttered|delivered)\s+by\b", re.I,
)
_CONCURRENT = re.compile(r"\b(?:amid(?:st)?|while|meanwhile|during|simultaneously|at the same time)\b", re.I)
_REASON = re.compile(
    r"\b(?:because|since|as|due to|owing to|thanks to|in response to|on account of|attribut\w+"
    r"|cause[sd]?|causing|reason|result\w*|trigger\w*|driv(?:e[ns]?|ing)|drove|fuel\w*|spark\w*"
    r"|prompt\w*|lead(?:s|ing)? to|led to|push\w*|weigh\w* on|impact\w*|affect\w*)\b", re.I,
)
_CAUSAL = re.compile(r"(?<![原基动成病])因(?!素|子|果|应)|导致|引发|致使|缘于|所致|归咎于|归因于|受[^。，；,;]{1,32}影响")

# A full name supplied for a job title changes the attribution. Limit this
# check to grammatical speakers, not arbitrary capitalized article titles.
_SPEECH = r"\s*(?:表示|称|说|指出|警告|认为|宣布|呼吁)"
_PERSON = re.compile(r"(?<![a-zA-Z])([A-Z][a-z]+ [A-Z][a-z]+)" + _SPEECH)


def _added_person(original: str, translated: str) -> bool:
    if not re.search(_SPEECH, translated):
        return False
    from src.collectors.figures import _FINNHUB_FALLBACK_ALIASES

    for match in _PERSON.finditer(translated):
        name = match[1]
        if re.search(r"(?<![A-Za-z])" + re.escape(name) + r"(?![A-Za-z])", original, re.I):
            continue
        if not any(name in aliases and cn in original for cn, aliases in _FINNHUB_FALLBACK_ALIASES.items()):
            return True
    for cn, aliases in _FINNHUB_FALLBACK_ALIASES.items():
        if cn.isascii() or cn not in translated or cn in original:
            continue
        if (re.search(re.escape(cn) + _SPEECH, translated)
                and not any(re.search(r"\b" + re.escape(alias) + r"\b", original, re.I) for alias in aliases)):
            return True
    return False


def attribution_errors(original: str, translated: str) -> list[str]:
    """Diagnose unsupported additions. Never infer attribution from search metadata."""
    errors = []
    if _SPEAKER_ADDED.search(translated):
        for match in _HEARD.finditer(original):
            if _EXPLICIT.search(match[1]):
                continue
            if _SOURCE_AFTER.match(original[match.end():]) or _SOURCE_CONTEXT.search(original):
                continue
            errors.append("unsupported_speaker")
            break
    if _CONCURRENT.search(original) and _CAUSAL.search(translated) and not _REASON.search(original):
        errors.append("unsupported_cause")
    if _added_person(original, translated):
        errors.append("unsupported_person")
    return errors
