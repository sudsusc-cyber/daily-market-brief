"""Rank complete, source-checked company sentences without generating text.

A press-release biography can mention a holding without explaining its role.
Compare the actor, action and object in the underlying statements. Keep the
original lead whenever there is no demonstrable improvement.
"""

import re
from collections.abc import Callable

from src.processors.event_semantics import MODALITY, NEGATION, has_event

# Removed for comparison only. The returned excerpt is always a whole input.
_PROFILE = re.compile(
    r"^(?P<actor>[^,;:!?]{2,80}),\s+(?:an?|the)\s+[^,;:!?]{3,180}\b"
    r"(?:company|firm|group|leader|partner|supplier|provider|maker|manufacturer|operator|"
    r"developer|distributor|retailer|bank|insurer|producer)\b[^,;:!?]{0,60},\s+",
    re.I,
)
_PROMOTION = re.compile(
    r"\b(?:leading|world[- ]class|industry[- ]first|award[- ]winning|unrivalled|"
    r"revolutionary|groundbreaking|best[- ]in[- ]class|global leader)\b|全球领先|行业领先",
    re.I,
)
_SCOPED = re.compile(
    rf"{NEGATION}|{MODALITY}|"
    r"\b(?:if|unless|only|excluding|except|subject to|contingent|conditional|pilot|trial|"
    r"limited|temporary|initially|pending|alleg\w*|estimat\w*|preliminary|according to|"
    r"before|after|until|through|since|next|last|earlier|previously|today|yesterday|"
    r"tomorrow|[a-z]+day|quarter|fiscal|annual|month|year|up to|at least|more than|less than|"
    r"headquartered|based|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b",
    re.I,
)
_NUMBER = re.compile(
    r"[$€£¥]?[+-]?\d+(?:[.,]\d+)*(?:%|[a-z]+)?|"
    r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozen|"
    r"hundred|thousand|million|billion|trillion)\b",
    re.I,
)
_WORD = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")
_PREPOSITION = {"for", "to", "in", "by", "with", "across", "from", "at", "on", "under"}
_ARTICLE = {"a", "an", "the", "its", "new"}


def measured_change(headline: str, text: str) -> bool:
    """A dated change in an operating measure can be news without a filing verb."""
    return bool(
        not (_SCOPED.search(headline) or _NUMBER.search(headline))
        and re.search(r"\d[\d,.]*\s*%|[$€£¥]\s*\d", text)
        and re.search(r"\b(?:months?|quarters?|years?|Q[1-4]|20\d\d)\b|季度|同比|环比", text, re.I)
        and re.search(
            r"\b(?:shipments?|output|production|orders?|contracts?|subscribers?|capacity|"
            r"volumes?|customers?|bookings?|inventory|costs?|margins?)\b"
            r"|出货量|产量|订单|合同|订户|产能|销量|客户|库存|成本|利润率",
            text,
            re.I,
        )
        and not re.search(
            r"\b(?:stocks?|shares?|valuation|investors?|market cap)\b|股价|市值|估值", text, re.I
        )
        and has_event(text, "raise", "cut", "fall")
    )


def _verb_forms(word: str) -> set[str]:
    forms = {word}
    for ending in ("s", "es", "ed"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            forms.add(word[: -len(ending)])
    if word.endswith("ed"):
        forms.add(word[:-1])
    return forms


def _aligned_objects(first: list[str], second: list[str]) -> tuple[list[str], list[str]] | None:
    """Find the action after a shared actor. Accept tense inflections, not synonyms."""
    for i in range(1, min(len(first), len(second)) - 1):
        if first[i - 1] != second[i - 1]:
            break
        a = i + (first[i] in {"has", "have"})
        b = i + (second[i] in {"has", "have"})
        if not (_verb_forms(first[a]) & _verb_forms(second[b])):
            continue
        if first[a] == second[b] and not first[a].endswith(("s", "ed")):
            continue
        left, right = first[a + 1 :], second[b + 1 :]
        if left and right:
            return left, right
    return None


def _object(words: list[str]) -> list[str]:
    end = next((i for i, word in enumerate(words) if word in _PREPOSITION), len(words))
    return [word for word in words[:end] if word not in _ARTICLE]


def _preserves(required: list[str], available: list[str]) -> bool:
    """Order matters for counterparties, quantities and geographic routes."""
    remaining = iter(available)
    return all(word in remaining for word in required)


def promotional_announcement(headline: str, sentence: str) -> bool:
    """A newswire's announcement date is distinct from an effective date."""
    release = re.split(r"\b(?:today\s+)?announc(?:es|ed)\b", sentence, maxsplit=1, flags=re.I)
    if len(release) != 2 or not _PROMOTION.search(release[0]) or _PROMOTION.search(headline):
        return False
    intro, action = release
    if _SCOPED.search(intro + action) or _NUMBER.search(sentence) or _SCOPED.search(headline):
        return False
    if re.search(r"\b(?:in|from|across|near|within|throughout)\s+[A-Z]", action):
        return False
    # Require the lead issuer, the announced action and a shared object phrase.
    words = _WORD.findall(headline.lower())
    claim = [word for word in _WORD.findall(action.lower()) if word not in _ARTICLE]
    if not words or not claim or words[:1] != _WORD.findall(intro.lower())[:1]:
        return False
    return any(
        claim[0] in _verb_forms(verb) and " ".join(words[i + 1 : i + 3]) in action.lower()
        for i, verb in enumerate(words[:-2])
        if i
    )


def _prefer(candidate: str, current: str, names_holding: Callable[[str], bool]) -> bool:
    if not candidate or _PROMOTION.search(candidate) or _PROFILE.search(candidate):
        return False
    if re.match(r"(?:It|They|We|This|That|These|Those|The company)\b", candidate, re.I):
        return False
    # Never shorten a qualified claim or a multi-sentence context span.
    if any(
        _SCOPED.search(text) or re.search(r"[;?!]|[.]\s+[A-Z]", text)
        for text in (current, candidate)
    ):
        return False
    lead, profile = _PROFILE.subn(r"\g<actor> ", current, count=1)
    counts = _NUMBER.findall(current.lower())
    new_counts = _NUMBER.findall(candidate.lower())
    if counts and counts != new_counts:
        return False

    original = _WORD.findall(lead)
    new = _WORD.findall(candidate.lower())
    aligned = _aligned_objects([word.lower() for word in original], new)
    if not aligned:
        return False
    old_tail, new_tail = aligned
    old_object, new_object = _object(old_tail), _object(new_tail)
    if not old_object or not new_object or old_object[-1] != new_object[-1]:
        return False

    # If the holding appears only in an introductory credential, prefer an
    # explicit operating relationship. Keep the same core object and names.
    if profile and not names_holding(lead):
        event = original[-len(old_tail) :]
        end = old_tail.index(old_object[-1])
        named = [
            word.lower()
            for n, word in enumerate(event)
            if word.isupper() or (n > end and word[:1].isupper())
        ]
        return (
            _preserves(new_object, old_object)
            and _preserves(named, new_tail)
            and names_holding(" ".join(new_tail))
        )

    # A cleaner alternative cannot lose an object modifier, a place or a
    # counterparty. Purpose clauses can use "for" or "to help".
    content = [word for word in old_tail if word not in _ARTICLE | {"for", "using"}]
    if not _preserves(content, new_tail):
        return False
    return bool(
        profile or new_counts != counts or set(new_tail) - set(old_tail) - _ARTICLE - _PREPOSITION
    )


def choose_company_excerpt(
    headline: str, leads: list[str], *, names_holding: Callable[[str], bool]
) -> str:
    """All alternatives already passed the source and holding checks."""
    best = leads[0]
    for candidate in (*leads[1:], headline):
        if _prefer(candidate, best, names_holding):
            best = candidate
    return best
