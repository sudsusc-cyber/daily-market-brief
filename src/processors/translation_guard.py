"""Deterministic checks on complete source translations, not semantic proof.

Translations are separately labelled in the audit. These checks reject changed
quantities, currencies, entities, modality and selected material event states.
They never authorize arbitrary summaries or use an LLM to approve its own text.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from decimal import Decimal
from functools import cache

from src.processors.event_semantics import (
    EVENTS as _EVENTS,
)
from src.processors.event_semantics import (
    MODALITY as _BASE_MODALITY,
)
from src.processors.event_semantics import (
    NEGATION as _BASE_NEGATION,
)
from src.processors.event_semantics import (
    document_types,
    normalize_event_text,
)
from src.processors.presentation_vocabulary import _LOCALIZED_TERMS_V9
from src.processors.translation_attribution import attribution_errors

_NEGATION = _BASE_NEGATION + r"|[未没不](?=持有|拥有|启动|盈利|预计|预期|上升|上涨|下降|下跌|增长|同意)|\b(?:fails?|failed) to\b"
_PURPOSE = r"\baimed at(?=\s+[a-z]+ing\b)"
_MODALITY = _BASE_MODALITY + r"|\b(?:expecting|potentially)\b|将(?=下令)|" + _PURPOSE

_ENTITIES = {
    "Microsoft": ("Microsoft", "微软"), "Google": ("Google", "谷歌"),
    "Alphabet": ("Alphabet",), "Apple": ("Apple", "苹果"),
    "Nvidia": ("Nvidia", "英伟达"), "OpenAI": ("OpenAI",),
    "Anthropic": ("Anthropic",), "Amazon": ("Amazon", "亚马逊"),
    "Meta": ("Meta",), "Tesla": ("Tesla", "特斯拉"),
    "Mastercard": ("Mastercard", "万事达"),
    "Fed": ("Fed", "Federal Reserve", "美联储"),
    "UN": ("UN", "联合国"), "TPU": ("TPU",), "OS": ("OS", "操作系统"), "IP": ("IP", "知识产权"),
    "ECB": ("ECB", "European Central Bank", "欧洲央行"),
    "Buffett": ("Buffett", "巴菲特"), "Huang": ("Huang", "黄仁勋"),
    "Altman": ("Altman", "奥特曼"), "Nadella": ("Nadella", "纳德拉"),
    "TSMC": ("TSMC", "Taiwan Semiconductor", "台积电"),
    "Tencent": ("Tencent", "腾讯"), "Berkshire": ("Berkshire", "伯克希尔"),
    "New York": ("New York", "纽约"),
    "EU": ("EU", "European Union", "欧盟"),
    "UAE": ("UAE", "United Arab Emirates", "阿联酋", "阿拉伯联合酋长国"),
}
_SCALE = {"thousand": 1000, "million": 10**6, "billion": 10**9,
          "trillion": 10**12, "b": 10**9, "bn": 10**9, "m": 10**6, "mn": 10**6, "千": 1000, "万": 10**4, "亿": 10**8, "万亿": 10**12}
_CURRENCIES = {
    "USD": ("美元", "dollar", "dollars", "usd", "$", "us$"),
    "HKD": ("港元", "hkd", "hk$"), "EUR": ("欧元", "eur", "€"),
    "TWD": ("新台币", "台币", "twd", "nt$"),
}
_CURRENCY = {alias: code for code, aliases in _CURRENCIES.items() for alias in aliases}
_NUMBER = re.compile(
    r"(?:(?P<prefix>(?<![A-Za-z0-9_])(?:USD|HKD|EUR|TWD)|(?:US|HK|NT)?\$|€|新台币|台币)\s*)?"
    r"(?P<n>[+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(?P<scale>trillion|billion|million|thousand|(?:bn|mn|b|m)(?![A-Za-z0-9_])|万亿|亿|万|千)?"
    r"(?:\s*-\s*|\s*)(?P<unit>%|percent(?:age points?)?|basis points?|bps?|基点|个百分点|"
    r"美元|港元|欧元|新台币|台币|dollars?|(?:USD|HKD|EUR|TWD)(?![A-Za-z0-9_])|years?|months?|days?|weeks?|decades?|年|个月|天|周)?",
    re.I,
)


def _currency_identifier_text(match: re.Match) -> str:
    """Exclude monetary currency codes only after the amount/unit check."""
    prefix = match['prefix'] or ''
    # Bare TWD6 and TWD6-Pro could be identifiers. A scale disambiguates TWD6.9bn.
    if prefix.upper() in _CURRENCIES and match.end('prefix') == match.start('n') and not match['scale']:
        return match[0]
    if prefix or (match['unit'] or '').lower() in _CURRENCY:
        return ' ' + match['n'] + ' '
    return match[0]


_MONTH = r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
_MONTH_VALUES = {name: i for i, name in enumerate(
    ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'), 1)}


def _calendar_months(text: str):
    for match in re.finditer(r"\b(?:" + _MONTH + r")\b", text, re.I):
        # May and March are also verbs. Require calendar syntax for them.
        if match[0].lower() in ('may', 'march') and not (
            re.search(r"\b(?:in|since|during|by|after|before|until|from|of|this|last|next|year to|year ended|year ending|year through)\s*$", text[:match.start()], re.I)
            or re.match(r"\s+(?:\d|estimates?\b|results?\b|data\b|figures?\b|forecasts?\b|earnings\b|looms?\b)", text[match.end():], re.I)
        ):
            continue
        yield match


def _annual_windows(text: str) -> tuple[str, Counter]:
    """Bind a rolling twelve-month period to its end month, not a calendar year."""
    counts = Counter()

    def english(match):
        counts[_MONTH_VALUES[match[1][:3].lower()]] += 1
        return " "

    def chinese(match):
        counts[int(match[1])] += 1
        return " "

    text = re.sub(r"\b(?:the |a )?year (?:to|through|ended|ending) (" + _MONTH + r")\b(?!\s*\d)",
                  english, text, flags=re.I)
    text = re.sub(r"(?:截至|截止到|截至到)\s*(1[0-2]|[1-9])\s*月(?:底|末)?(?:的)?(?:过去|这)?"
                  r"(?:一整?年|1年|12个月|十二个月)", chinese, text)
    return text, counts


def _relative_calendar_periods(text: str) -> set[tuple[str, str]]:
    """Relative calendar periods are material even when no date is numeric."""
    result = set()
    cn_units = {'year': '年', 'quarter': '季(?:度)?', 'month': '个?月', 'week': '周|星期'}
    cn_prefixes = {'previous': '上|上一|前一', 'current': '本|这(?:一|个)?', 'next': '下|下一'}
    en_prefixes = {'previous': 'last|previous', 'current': 'this|current', 'next': 'next|following'}
    for unit, cn in cn_units.items():
        for direction, en in en_prefixes.items():
            if (re.search(r'\b(?:' + en + r')\s+' + unit + r'\b', text, re.I)
                    or re.search(r'(?:' + cn_prefixes[direction] + r')(?:' + cn + r')'
                                 + (r'(?!多|余|(?:以)?来|新[高低])' if direction == 'next' else ''), text)):
                result.add((direction, unit))
    for word, direction in {'去年': 'previous', '今年': 'current', '明年': 'next', '次年': 'next'}.items():
        if word in text:
            result.add((direction, 'year'))
    return result


def _quantities(text: str) -> Counter:
    result = Counter()
    months = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
              "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
    def english_date(match):
        result[("date", months[match[1][:3].lower()], int(match[2]), match[3] or "")] += 1
        return " "
    def chinese_date(match):
        result[("date", int(match[2]), int(match[3]), match[1] or "")] += 1
        return " "
    text = re.sub(r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(\d{1,2})(?:,?\s+(\d{4}))?\b", english_date, text, flags=re.I)
    text = re.sub(r"(?:(\d{4})\s*年)?\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", chinese_date, text)
    for match in reversed(list(_calendar_months(text))):
        result[("month", _MONTH_VALUES[match[0][:3].lower()])] += 1
        text = text[:match.start()] + ' ' + text[match.end():]
    def month_number(match):
        result[("month", int(match[1]))] += 1
        return ' '
    calendar_counts = dict(zip(('一', '二', '三', '四', '五', '六', '七', '八', '九', '十', '十一', '十二'), range(1, 13), strict=True))
    text = re.sub(r"(?<![一二三四五六七八九十])(十二|十一|十|[一二三四五六七八九])(?=月)",
                  lambda m: str(calendar_counts[m[1]]), text)
    text = re.sub(r"(?<!\d)(1[0-2]|[1-9])\s*月", month_number, text)
    def quarter(match):
        raw = match[1] or match[2]
        result[("quarter", int(raw) if raw.isdigit() else '一二三四'.index(raw) + 1)] += 1
        return ' '
    text = re.sub(r"\bQ([1-4])\b|(?<![上下前后])第?([一二三四1-4])季度", quarter, text, flags=re.I)
    # Standalone calendar years match English "by 2030"; full dates were handled above.
    text = re.sub(r"(?<!\d)([12]\d{3})\s*年", r"\1", text)
    # Normalize written durations only, never arbitrary words or company names.
    en_counts = dict(zip(["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"], range(1, 13), strict=True))
    zh_counts = dict(zip(["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二"], range(1, 13), strict=True))
    zh_counts["两"] = 2
    text = re.sub(r"\b(" + "|".join(en_counts) + r")(?=\s+(?:years?|months?|days?|weeks?|decades?)\b)", lambda m: str(en_counts[m[0].lower()]), text, flags=re.I)
    ordinals = {'first': 1, 'second': 2, 'third': 3, 'fourth': 4, 'fifth': 5}
    text = re.sub(r"\b(" + "|".join(ordinals) + r")(?=\s+(?:days?|weeks?)\b)",
                  lambda m: str(ordinals[m[0].lower()]), text, flags=re.I)
    text = re.sub(r"\ba(?=\s+(?:day|week|month|year|decade)\b)", "1", text, flags=re.I)
    def chinese_count(match):
        raw = match[0]
        if "十" in raw:
            tens, ones = raw.split("十")
            return str((zh_counts[tens] if tens else 1) * 10 + (zh_counts[ones] if ones else 0))
        return str(zh_counts[raw])
    text = re.sub(r"[一二三四五六七八九]?十[一二三四五六七八九]?(?=多?年|个月|天|周)|[一二两三四五六七八九](?=多?年|个月|天|周)", chinese_count, text)
    text = re.sub(r"(\d+)多年", r" more than \1年", text)
    text = re.sub(r"(\d+)(年|个月|天|周)多", r" more than \1\2", text)
    text = re.sub(r'(?<=\d)\s+consecutive(?=\s+(?:years?|months?|days?|weeks?)\b)', '', text, flags=re.I)
    for match in _NUMBER.finditer(text):
        value = Decimal(match['n'].replace(',', '')) * _SCALE.get((match['scale'] or '').lower(), 1)
        unit = (match['unit'] or '').lower()
        if unit in ('decade', 'decades'):
            unit = 'years'
            value *= 10
        elif unit in ('year', 'years', '年'):
            unit = 'years'
        elif unit in ('month', 'months', '个月'):
            unit = 'months'
        elif unit in ('week', 'weeks', '周'):
            unit = 'weeks'
        elif unit in ('day', 'days', '天'):
            unit = 'days'
        elif unit in ('%', 'percent'):
            unit = 'percent'
        elif unit in ('percentage point', 'percentage points', '个百分点'):
            unit = 'percentage_points'
        elif unit in ('basis point', 'basis points', 'bp', 'bps', '基点'):
            unit = 'basis_points'
        else:
            unit = _CURRENCY.get(unit, unit)
        if match['prefix']:
            prefix = _CURRENCY[match['prefix'].lower()]
            unit = prefix if not unit or unit == prefix else (prefix, unit)
        result[(value, unit)] += 1
        before = text[max(0, match.start() - 20):match.start()]
        before = before.rstrip()
        # "over seven years" is a service period, unlike "over $7 billion".
        greater = r"(?:\bmore than|超过|逾)\s*$"
        if unit not in ('years', 'months', 'weeks', 'days'):
            greater = r"(?:\bmore than|\bover|超过|逾)\s*$"
        if re.search(greater, before, re.I):
            result[("bound", value, unit, "gt")] += 1
        elif re.search(r"(?:\bup to|(?:最多|最高|至多)(?:可|将)?(?:增派|派遣|提供|借出|发行|投入|投资|支付|筹集|融资)?(?:达|达到)?)\s*$", before, re.I):
            result[("bound", value, unit, "le")] += 1
        elif re.search(r"(?:\bless than|\bunder|不足|少于|不到)\s*$", before, re.I):
            result[("bound", value, unit, "lt")] += 1
    return result


def _contains(text: str, alias: str) -> bool:
    pattern = re.escape(alias)
    if alias.isascii():
        # English acronym plurals are grammar, not a new identifier: GPUs/GPU.
        # Only a lowercase plural suffix is optional; AWS and GPT-6 stay exact.
        if re.fullmatch(r"[A-Z]{2,}", alias):
            pattern += r"(?-i:s)?"
        pattern = rf"(?<![A-Za-z0-9_]){pattern}(?![A-Za-z0-9_])"
    return bool(re.search(pattern, text, re.I))


def _entity_order(text: str) -> list[str]:
    positions = []
    for entity, aliases in _ENTITIES.items():
        hits = []
        for alias in aliases:
            pattern = re.escape(alias)
            if alias.isascii():
                if re.fullmatch(r"[A-Z]{2,}", alias):
                    pattern += r"(?-i:s)?"
                pattern = rf"(?<![A-Za-z0-9_]){pattern}(?![A-Za-z0-9_])"
            hits.extend(m.start() for m in re.finditer(pattern, text, re.I))
        if hits:
            positions.append((min(hits), entity))
    return [entity for _, entity in sorted(positions)]


_SPEAKER_ROLES = {
    "witness": "证人", "eyewitness": "目击者", "spokesperson": "发言人",
    "spokesman": "发言人", "spokeswoman": "发言人", "bodyguard": "保镖",
}
_EN_ROLE = re.compile(r"^(?:a|an|the) (" + "|".join(_SPEAKER_ROLES) + r") (?:says|said)\b", re.I)
_ZH_ROLE = re.compile(r"^(?:一名|一位|该)?(" + "|".join(dict.fromkeys(_SPEAKER_ROLES.values())) + r")\s*(?:称|表示|说)")


@cache
def _reported_name() -> re.Pattern:
    # Bind only registered names at a grammatical boundary. A surname inside
    # another person's name, or an object mentioned in a quote, is not a credit.
    from src.collectors.figures import FIGURES
    from src.processors.translation_names import FULL_IDENTITIES

    names = set(FULL_IDENTITIES) | {label.casefold() for label, _, _, _ in FIGURES}
    byline = "|".join(map(re.escape, sorted(names)))
    quote = r'(?:“[^”]+”|‘[^’]+’|"[^"]+"|\x27[^\x27]+\x27)(?:\s*[:,])?\s*'
    # “...,” NAME says of TOPIC → NAME 在谈到 TOPIC 时表示，...
    # Capture the topic instead of treating it as part of the speaker's name.
    topic = (r"(?:当|在)?(?:谈到|谈及|提到|提及|说起|谈论|讨论|被问及|被问到|回应)"
             r"[^，,。！？；：:]{1,90}?时\s*[,，]?\s*")
    # Try a leading byline first. A plain comma can introduce a trailing
    # credit only if no further claim follows it.
    return re.compile(
        rf"^(?:{quote}|(?P<tail>[^,，:：。!?]+[,，]\s*)|[^,，:：。!?]+。\s*|(?P<front_topic>{topic}))??"
        rf"(?P<speaker>{byline})"
        r"(?:\s+(?:says?|said|warns?|warned|notes?|noted|writes?|wrote|adds?|added|states?|stated)\b"
        rf"|\s*(?P<topic>{topic}|(?:就|针对|对于)[^，,。！？；：:]{{1,90}}?)?"
        r"(?:称(?!赞|为|作)|表示|说(?!服|明|法)|警告|指出|写道|补充道|强调))"
        r"(?(tail)(?=\s*(?:[-–—|]|[。.]?$)))",
        re.I,
    )


def _claim_entity_order(text: str, *, formal_names: bool = False) -> list[str]:
    # Keep an unnamed witness distinct from an identified witness or a different role.
    match = _EN_ROLE.match(text) or _ZH_ROLE.match(text)
    if match:
        role = _SPEAKER_ROLES.get(match[1].lower(), match[1])
        return ["role:" + role, *_entity_order(text[match.end():])]
    # Attribution order is independent of the actor/object order in the claim.
    name = r"(?:[A-Z][a-z]+(?: [A-Z][a-z]+){0,3}|[一-鿿·]{2,12})"
    if formal_names:
        from src.processors.translation_names import ENGLISH_PATTERN, FULL_IDENTITIES

        name = "(?:" + ENGLISH_PATTERN + "|" + name + ")"
        # Match the organization, title and *registered full name* separately.
        # A compact CJK byline must not be read as one undifferentiated company.
        executive = re.match(
            r"^(?P<issuer>[^，,。；！？.?!]{1,42}?)\s*(?P<title>CEO|首席执行官)\s*"
            r"(?P<full>[^。，,：:；！？.?!]{2,42}?)\s*(?:says?\b|said\b|称|表示|说)", text, re.I,
        )
        if executive:
            full = FULL_IDENTITIES.get(executive["full"].strip().casefold())
            issuer = executive["issuer"].strip()
            company = next((key for key, aliases in _ENTITIES.items()
                            if any(alias.casefold() == issuer.casefold() for alias in aliases)), None)
            if full and company:
                return [company, "CEO", "full:" + full, *_entity_order(text[executive.end():])]
    # A heading can put a quote before the speaker and more of the claim
    # afterwards. Compare both pieces in their original order, without moving
    # or dropping a single entity inside the claim.
    patterns = [_reported_name(),
                r"[，,]\s*(?P<speaker>" + name + r")\s*(?:称|表示|说)(?=\s*(?:[-–—|]|[。.]?$))",
                r",\s*(?P<speaker>" + name + r")\s+(?i:says|said)\b(?=\s*(?:[-–—|]|[。.]?$))",
                r"^(?P<speaker>" + name + r")\s+(?i:says|said)\s+",
                # "calls it '…'" introduces an assessment, unlike "calls for" or "calls it off".
                r"^(?P<speaker>" + name + r")\s+(?i:calls?|called)\s+(?i:it)\s+(?=['\"‘“])",
                r"^(?P<speaker>" + name + r")\s*(?:称|表示|说)[，,:：]?\s*"]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            # The same speaker may use an English or Chinese spelling. Keep
            # actor/object order in the claim; normalize only the attribution.
            from src.collectors.figures import _FINNHUB_FALLBACK_ALIASES

            raw_name = match['speaker'].strip()
            # Restore the original quote–topic order, keeping every entity in
            # both spans. A topic must never swallow a reversed claim.
            parts = match.groupdict()
            prefix = "" if parts.get("front_topic") else text[:match.start("speaker")]
            topic = parts.get("front_topic") or parts.get("topic") or ""
            claim = " ".join((prefix, text[match.end():], topic))
            if formal_names and raw_name.casefold() in FULL_IDENTITIES:
                return ["full:" + FULL_IDENTITIES[raw_name.casefold()], *_entity_order(claim)]
            # Full names must match a registered full alias, not just a surname.
            # This prevents Alex Altman from becoming Sam Altman.
            identity = next((person for person, aliases in _FINNHUB_FALLBACK_ALIASES.items()
                             if raw_name.casefold() in {alias.casefold() for alias in (person, *aliases)}), None)
            if identity is None:
                person_aliases = {alias.casefold() for person, aliases in _FINNHUB_FALLBACK_ALIASES.items()
                                  for alias in (person, *aliases)}
                organizations = [entity for entity in _entity_order(raw_name)
                                 if not any(alias.casefold() in person_aliases for alias in _ENTITIES[entity])]
                identity = organizations[0] if len(organizations) == 1 else raw_name.casefold()
            return ['speaker:' + identity, *_entity_order(claim)]
    return _entity_order(text)


def _scoped_states(text: str, *, forecast: bool = False) -> set[tuple]:
    states = set()
    # Bind polarity/modality to the event clause so a 'not' elsewhere cannot
    # bless a reversed approval/completion assertion.
    events = ("approval", "completion", "acquisition", "launch", "payment", "person_release",
              "asset_release", "reserve_drawdown", "pause", "cancel", "delay")
    if forecast:
        events += ("raise", "cut", "fall", "revenue", "profit")
    # In "may cancel if talks fail to ..." the failure belongs to the
    # condition and does not negate the preceding decision.
    text = re.sub(r"\bif\b(?=[^,;.!?]{0,80}\b(?:fails?|failed) to\b)", ",if", text, flags=re.I)
    for clause in re.split(r"[，,；;。!?]|\bbut\b|但是|但", text, flags=re.I):
        for event in events:
            if re.search(_EVENTS[event], clause, re.I):
                states.add((event, bool(re.search(_NEGATION, clause, re.I)),
                            bool(re.search(_MODALITY, clause, re.I))))
    return states


def _financial_bindings(text: str) -> dict:
    """Keep revenue and EPS figures attached to their own clauses, not a number bag."""
    bindings = {}
    for clause in re.split(r'[，；;。]|(?<!\d),(?!\d)|\bwhile\b|\bwhereas\b|而', text, flags=re.I):
        metrics = [name for name, pattern in {
            'revenue': r'\brevenues?\b|营收|收入', 'eps': r'\bEPS\b|每股收益',
        }.items() if re.search(pattern, clause, re.I)]
        for metric in metrics:
            bindings.setdefault(metric, []).append((
                _quantities(clause),
                bool(re.search(_EVENTS['raise'], clause, re.I)),
                bool(re.search(_EVENTS['cut'] + '|' + _EVENTS['fall'], clause, re.I)),
            ))
    return bindings


def _localization_spans(text: str) -> list[tuple[int, int, str]]:
    aliases = {**_LOCALIZED_TERMS_V9, **{name: name for name in _LOCALIZED_TERMS_V9.values()}}
    # Spacing at the script boundary is optional. Match the actual text so
    # currency-to-place distances still use the original character offsets.
    aliases["AI智能体"] = "AI 智能体"
    # A geographic exclusion is distinct from a mention of the country.
    aliases.update(dict.fromkeys(
        ("non-U.S.", "non-U.S", "non-US", "非美国", "美国以外", "美国之外", "美国境外", "除美国外"),
        "非美国",
    ))
    # Diplomatic direction compounds name countries too; never treat a bare
    # single character inside a product/company name as a country.
    countries = {'China': '中国', 'United States': '美国', 'United Kingdom': '英国', 'Japan': '日本', 'South Korea': '韩国', 'Germany': '德国', 'France': '法国', 'Russia': '俄罗斯'}
    aliases.update(countries)
    aliases.update({name: name for name in countries.values()})
    for short, full in {'华': '中国', '美': '美国', '英': '英国', '日': '日本', '韩': '韩国', '德': '德国', '法': '法国', '俄': '俄罗斯'}.items():
        aliases.update({prefix + short: full for prefix in ('对', '赴', '访', '输')})
    # Longest-first matching treats Bank of Japan as an institution, not as a
    # separate country mention. Product identifiers are outside this glossary.
    alternatives = []
    for alias in sorted(aliases, key=len, reverse=True):
        alternatives.append((r'(?<![A-Za-z])' if alias[0].isascii() else '') + re.escape(alias)
                            + (r'(?![A-Za-z])' if alias.isascii() else ''))
    lookup = {key.casefold(): value for key, value in aliases.items()}
    return [(match.start(), match.end(), lookup[match[0].casefold()])
            for match in re.finditer('|'.join(alternatives), text, re.I)]


def _localization_mentions(text: str) -> list[str]:
    return [name for _, _, name in _localization_spans(text)]


def _localized_amount_bindings(text: str) -> dict:
    """Bind explicit monetary amounts to nearby locations within each clause.

    Compare relations rather than word order: translating a background clause
    first must not swap the geography of a monetary investment. Ties are kept
    as ambiguous, never resolved by the order in which a name appears.
    """
    result = {}
    for clause in re.split(r'[，；;。]|(?<!\d),(?!\d)', text):
        places = _localization_spans(clause)
        if not places:
            continue
        for match in _NUMBER.finditer(clause):
            money = Counter({key: n for key, n in _quantities(match[0]).items()
                             if len(key) == 2 and key[1] in _CURRENCIES})
            if not money:
                continue
            distances = [(max(start - match.end(), match.start() - end, 0), name)
                         for start, end, name in places]
            nearest = min(distance for distance, _ in distances)
            names = tuple(sorted({name for distance, name in distances if distance == nearest}))
            result.setdefault(names, Counter()).update(money)
    return result


def _capital_amount_bindings(text: str) -> dict:
    """Keep authorization balances separate from increments and execution.

    A bag of correct dollar amounts still permits swapping their meanings.
    Bind each marked amount clause to a role for capital-return reporting.
    """
    if not re.search(r"buyback|repurchas|回购", text, re.I):
        return {}
    result = {}
    for clause in re.split(r"[，；;。]|(?<!\d),(?!\d)|\bwhile\b|\band bringing\b", text, flags=re.I):
        amounts = Counter({key: count for key, count in _quantities(clause).items()
                           if len(key) == 2 and key[1] in _CURRENCIES})
        if not amounts:
            continue
        # Remaining is more specific than 'total remaining'. Never collapse
        # remaining authorization into lifetime repurchases or total spending.
        if re.search(r"\bremaining\b|剩余|尚余|可用余额", clause, re.I):
            role = 'remaining_authorization'
        elif re.search(r"\badditional\b|新增|额外|追加", clause, re.I):
            role = 'additional_authorization'
        elif re.search(r"\b(?:spent|repurchased|bought back|executed)\b|已(?:经)?(?:回购|执行)|实际(?:执行|回购)", clause, re.I):
            role = 'executed_repurchases'
        elif re.search(r"\btotal\b|总额|合计|累计", clause, re.I):
            role = 'total'
        else:
            continue
        result.setdefault(role, Counter()).update(amounts)
    return result


def _economic_amount_roles(text: str) -> dict:
    """Bind monetary quantities to explicit economic nouns, independent of issuer."""
    roles = {
        'managed_assets': r'assets under management|managed assets|管理资产|资产管理规模',
        'market_size': r'market opportunity|addressable market|市场空间|潜在市场规模',
        'revenue': r'\brevenues?\b|营收|收入',
        'expenditure': r'\b(?:spent|spend|spending|invested|invests?)\b|实际投入|投入|花费|支出',
    }
    result = {}
    for clause in re.split(r'[，；;。]|(?<!\d),(?!\d)', text):
        amounts = Counter({key: n for key, n in _quantities(clause).items()
                           if len(key) == 2 and key[1] in _CURRENCIES})
        matches = [role for role, pattern in roles.items() if re.search(pattern, clause, re.I)]
        # Ambiguous clauses are not assigned an invented single economic role.
        if amounts and len(matches) == 1:
            result.setdefault(matches[0], Counter()).update(amounts)
    return result


def _retail_exclusions(text: str) -> set[str]:
    """Compare named exclusions within the scope of the statistical qualifier."""
    pattern = (
        r"\b(?:excluding\b|excludes?\b|ex-)\s*"
        r"([^.;:!?]{1,65}?)"
        r"(?=\b(?:increased|grew|rose|fell|declined|including|were|was|in|from)\b|[.;:!?]|$)"
        r"|(?<![未没不])(?:剔除|扣除|除去|排除|不含|不包括|不计)([^，,。；;()]{1,28}?)"
        r"(?=后|的|在内|包括|增长|下降|同比|环比|[，,。；;()]|$)"
    )
    result = set()
    for match in re.finditer(pattern, text, re.I):
        result.add('exclusion')
        scope = match[1] or match[2]
        for name, category in {
            'autos': r'\b(?:autos?|automobiles?|(?:motor )?vehicles?|cars?)\b|汽车|机动车',
            'gas': r'\bgas(?:oline)?\b|汽油|加油站',
            'food': r'\bfood\b|食品|食物',
            'energy': r'\benergy\b|能源',
            'restaurants': r'\brestaurants?\b|餐饮|餐馆',
            'building_materials': r'\bbuilding materials\b|建材|建筑材料',
        }.items():
            if re.search(category, scope, re.I):
                result.add(name)
    return result


RENT_OUT = re.compile(
    r"\brent(?:s|ing|ed)?\b[^,;!?\n]{1,115}?\bto "
    r"(?:(?:some|select|its|their|other|more|several|major|large|local|global|Chinese|American|European|AI) ){0,3}"
    r"(?:customers?|firms?|clients?|businesses|companies)\b",
    re.I,
)
_RENT_CONTRAST = re.compile(r"\s+(?:instead of|rather than) selling\b", re.I)


def _rental_terms(original: str, translated: str, errors: list[str]) -> str:
    """For 'rent X to clients', confirm the lessor and any explicit alternative."""
    lease = RENT_OUT.search(original)
    if not lease:
        return translated
    if not re.search(r"出租|租给|租出", translated) or re.search(r"租用|租入|承租", translated):
        errors.append("rental_direction")
    if re.search(r"\bto some customers\b", lease[0], re.I) and not re.search(r"(?:部分|一些|某些)客户", translated):
        errors.append("rental_scope")
    if not _RENT_CONTRAST.match(original, lease.end()):
        return translated
    # Normalize just the negative contrast, after proving which verb it qualifies.
    # Other negatives in this sentence must still pass the usual checks.
    contrast = (r"((?:出租|租给|租出)[^。；;!?不没未非]{0,32}?)"
                r"(?:而不是|而非|而不|而并非)(?=(?:直接)?(?:出售|销售|卖出|卖给))")
    translated, count = re.subn(contrast, r"\1 contrast ", translated, count=1)
    if (not count or re.search(r"(?:不|未|没有|不能|不会)(?:再|向[^,。;]{1,12})?(?:出租|租给|租出)", translated)):
        errors.append("rental_alternative")
    return translated


def _credit_access(original: str, translated: str, errors: list[str]) -> str:
    """An affirmative 'shut out' can require a negative verb in Chinese."""
    if not re.search(
        r"\bcredit card (?:interest )?rate cap (?:may|might|could) shut (?:some )?people out\b",
        original, re.I,
    ):
        return translated
    # Normalize only this predicate for matching. All other negatives and
    # quantities, and the original candidate saved for publication, stay intact.
    access = (r"(?:无法|不能)(?:再)?(?:获得|取得|申请到|办到|办理|申请)(?:信用卡|信贷)"
              r"|(?:办不到|申请不到|拿不到|得不到)(?:信用卡|信贷)"
              r"|(?:拒之|挡在|排除在|拦在)门外")
    effect = re.search(r"(?<![不未没非])可能(?:会)?(?:使|让|将|把)?(?:有)?(?:一些|部分|某些|一部分)?"
                       r"(?:人|消费者|客户|借款人)(?:因此)?(?P<access>" + access + r")", translated)
    if not effect or not re.search(r"信用卡(?:利率|利息)(?:上限|限制)", translated):
        errors.append("credit_access")
        return translated
    return translated[:effect.start("access")] + "受限" + translated[effect.end("access"):]


_SET_ACTION = re.compile(
    r"\bset\s+to\s+(?P<verb>rise|fall|drop|increase|decline|grow|expand|raise|cut|"
    r"reduce|launch|release|acquire|approve|complete|pay|invest|impose)\b", re.I
)
_INTENT = r"(?<![不未没])(?:预计|预期|即将|料将|将会|将|准备(?!金)|计划|拟|有望|可能)"


def _news_intent(original: str, translated: str, errors: list[str]) -> tuple[str, str]:
    """Both 'is set to' and headline 'set to' flag a prospective action.

    Require the forecast on that action, not on an unrelated later clause.
    A level set to a number or an adjective is not an infinitive.
    """
    if not _SET_ACTION.search(original):
        if (re.search(r"准备(?:收购|发布|推出|完成|支付|降息|加息|投资|实施)", translated)
                and not re.search(_MODALITY + r"|\b(?:prepar\w*|ready)\b", original, re.I)):
            errors.append("modality")
        return original, translated
    spans = set()
    for match in _SET_ACTION.finditer(original):
        verb = match["verb"].lower()
        if verb == "impose":
            action = r"实施|施加|实行|征收|加征|开征|采取"
            for instrument, equivalent in (
                (r"export (?:controls|restrictions|curbs)", r"出口(?:管制|限制|控制)"),
                (r"sanctions", "制裁"), (r"tariffs", "关税"),
            ):
                if re.search(r"\b" + instrument + r"\b", original, re.I) and not re.search(equivalent, translated):
                    errors.append("policy_instrument")
            # A shipment's destination must not become the product's owner.
            if (re.search(r"\bexport (?:controls|restrictions|curbs) on [^.;\n]{1,65} to\b", original, re.I)
                    and not re.search(r"(?:输|运|销|出口)(?:往|至|到)|[向对][^，。的]{1,12}出口|对[华美英日韩德法俄](?!国|本|罗斯|格兰)", translated)):
                errors.append("export_destination")
        else:
            action = next((pattern for pattern in _EVENTS.values()
                           if re.fullmatch(pattern, verb, re.I)), None)
        forecast = action and re.search(
            rf"(?P<intent>{_INTENT})[^,;。；！？已未不没\n]{{0,40}}?(?:{action})", translated
        )
        if not forecast:
            errors.append("modality")
            return original, translated
        spans.add(forecast.span("intent"))
    # Use existing modality and event-scope checks; keep the actual predicates.
    original = _SET_ACTION.sub(r"will \g<verb>", original)
    for start, end in sorted(spans, reverse=True):
        translated = translated[:start] + "预计" + translated[end:]
    return original, translated


# A hyphenated comparative qualifies a product or service. It is not an
# assertion that the supplier has cut its prices. Leave separate verbs intact.
_LOWER_COST = re.compile(r"\blower[-‐‑]cost\b", re.I)
_COST_COMPARISON = re.compile(
    r"(?<![不未没非])(?:更低廉?|较低廉?|更少|较少)的?(?:成本|费用|价格|价钱)"
    r"|(?:成本|费用|价格)(?:更低|较低|更少|较少)|(?<![不未没非])更(?:便宜|实惠|廉价)"
)


def _comparative_cost(original: str, translated: str, errors: list[str]) -> str:
    if not _LOWER_COST.search(original):
        return original
    comparative = _LOWER_COST.sub("affordable", original)
    if not _COST_COMPARISON.search(translated):
        errors.append("comparative_cost")
    if (re.search(r"\bearlier\s+(?:and|&)\s+" + _LOWER_COST.pattern, original, re.I)
            and not re.search(r"(?<![不未没非])(?:更早|较早|提前)", translated)):
        errors.append("comparative_time")
    if (re.search(r"\bcall(?:s|ed|ing)? for\b", original, re.I)
            and not re.search(r"呼吁|敦促|主张|要求|倡议", translated)):
        errors.append("advocacy")
    if "降价" in translated and not re.search(_EVENTS["cut"], comparative, re.I):
        errors.append("cut")
    return comparative


def _expectation_predicates(original: str, translated: str, errors: list[str]) -> tuple[str, str]:
    # A forecast by market participants cannot be replaced by a prediction
    # about the market price in an unrelated clause.
    for role, equivalents in (
        ("traders?", "交易员|交易商|交易者"),
        ("investors?", "投资者|投资人"),
        ("analysts?", "分析师"),
        ("economists?", "经济学家"),
    ):
        if (re.search(rf"\b{role} (?:are |were |is |was )?(?:not )?expecting\b", original, re.I)
                and not re.search(rf"(?:{equivalents})(?:们|普遍|仍|也|均|不|未|的|并未|并不|表示|认为|，|,|\s){{0,8}}"
                                  r"(?:预计|预期|预料|预测)", translated)):
            errors.append("forecast_source")
    translated = re.sub(r"预料|预测", "预计", translated)
    if (not re.search(r"\bexpecting\b[^,;.!?]{0,60}\b(?:already|had|has|have)\b", original, re.I)
            and re.search(r"(?:预计|预期)[^,;。！？]{0,30}已(?!知)", translated)):
        errors.append("forecast_execution")
    if (re.search(r"\blimited (?:[a-z-]+ ){0,2}(?:impact|repercussions?|effects?|fallout)\b", original, re.I)
            and not re.search(r"(?:影响|冲击|后果|波及)[^,;。！？]{0,12}(?<![非无不])(?:有限|不大|很小|轻微)"
                              r"|(?:有限|轻微|很小)的?(?:影响|冲击|后果)", translated)):
        errors.append("impact_magnitude")
    # Keep a realised currency move attached to its own currency when
    # Chinese inverts the order of two market moves.
    for name, alias in ((r"(?:^|the |US |U\.S\. )dollar", "美元"), ("yen", "日元"), ("euro", "欧元")):
        if re.search(rf"\b{name} slipped\b", original, re.I):
            move = rf"({alias}(?:汇率)?(?:小幅|略有|继续|进一步)?)(?:走软|走弱|走低|下跌|下滑|回落|贬值)"
            translated, count = re.subn(move, r"\1下跌", translated)
            if not count:
                errors.append("currency_direction")
            original = re.sub(rf"\b({name}) slipped\b", r"\1 fell", original, flags=re.I)
    return original, translated


def _report_status(original: str, translated: str, errors: list[str]) -> tuple[str, str]:
    # An incoming officer has not taken office. Match the role before
    # consuming the paired time markers, leaving all other forecasts intact.
    if re.search(r"\bincoming\b", original, re.I):
        for role, title in (
            ("(?:house )?speaker", "议长"), ("president", "总统|总裁"),
            ("chief executive(?: officer)?|CEO", "首席执行官|CEO"),
            ("chair(?:man|woman|person)?", "主席|董事长"),
        ):
            if re.search(rf"\bincoming (?:{role})\b", original, re.I):
                translated, count = re.subn(
                    rf"(?<![不非未])即将(?=(?:上任|就任|就职)的?[^,。;]{{0,16}}(?:{title}))", "", translated, count=1,
                )
                if not count and not re.search(rf"候任[^,。;]{{0,16}}(?:{title})", translated):
                    errors.append("incoming_role")
    # A second clause cannot supply an unrelated negative or turn a
    # condition into a result that has already happened.
    condition = r"(?:如果|若|一旦|假如|前提是)[^,。;]{0,40}"
    if (re.search(r"\bif\b[^,;.!?]{0,80}\b(?:fails?|failed) to\b", original, re.I)
            and not re.search(condition + r"(?:未能|无法|没有|不能)", translated)):
        errors.append("negative_condition")
    if (re.search(r"\bif\b[^,;.!?]{0,80}\b(?:do|does) not agree to\b", original, re.I)
            and not re.search(condition + r"(?:不同意|未同意|拒绝)", translated)):
        errors.append("conditional_consent")
    # A completed attack is not a product launch. Require the matching
    # completed action, independent of any conditional follow-up threat.
    for action, verb in (("air ?strikes?", "空袭"), ("attacks?", "攻击|袭击|进攻")):
        if re.search(rf"\blaunched (?:an? )?{action}\b", original, re.I):
            action_zh = rf"(?:发动|发起|实施)了?(?:一次|一轮)?(?:{verb})"
            if (not re.search(action_zh, translated)
                    or re.search(r"(?:不|未|没有|将|拟|否认|计划|可能|准备|预计)(?:会|曾|已)?" + action_zh, translated)):
                errors.append("action_type")
            original = re.sub(rf"\blaunched (?=(?:an? )?{action}\b)", "carried out ", original, flags=re.I)
    if (re.search(r"\bthreatened\b[^.;!?]{0,80}\bif\b", original, re.I)
            and not re.search(r"(?:威胁|扬言)", translated)):
        errors.append("conditional_threat")
    return original, translated


def _report_predicates(original: str, translated: str, errors: list[str]) -> tuple[str, str]:
    """Match financial reporting idioms in the feature copy only."""
    if re.search(r"\bexpecting\b", original, re.I):
        original, translated = _expectation_predicates(original, translated, errors)
    if re.search(_PURPOSE, original, re.I):
        if not re.search(r"旨在|(?<!同)意在|力求|目的是|以便|为了", translated):
            errors.append("purpose")
        actions = {"reducing": "reduce", "increasing": "increase", "boosting": "boost", "expanding": "expand"}
        original = re.sub(r"\baimed at (\w+ing)\b", lambda m: "aims to " + actions[m[1].lower()]
                          if m[1].lower() in actions else m[0], original, flags=re.I)
        translated = re.sub(r"目的是|以便|为了", "旨在", translated)
    # With a punctuation boundary this is a list of included features, not
    # a statement that the supplier has finished a project.
    if re.search(r"[,—]\s*complete with\b", original, re.I):
        if not re.search(r"(?<![不未没])(?:配备|配有|附带|自带|包含|带有)", translated):
            errors.append("included_feature")
        original = re.sub(r"([,—]\s*)complete with\b", r"\1including", original, flags=re.I)
    # 'Settled lower' describes a market fall. 'Lower rates' must continue
    # to be checked separately as an active cut.
    if re.search(r"\b(?:settled|closed|ended) lower\b", original, re.I):
        original = re.sub(r"\b(?:settled|closed|ended) lower\b", "fell", original, flags=re.I)
        translated = re.sub(r"收低|收跌|低收", "下跌", translated)
    # The financial measure 每股收益 is EPS, not an additional, separate
    # profit event. Never substitute ticker or model identifiers.
    if re.search(r"\bEPS\b", original) and not re.search(r"[(：:$]\s*EPS\b|\bEPS[-.]\w", original):
        translated = translated.replace("每股收益", " EPS ")
    original = re.sub(r"\bjump(?:s|ed|ing)?(?=\s+(?:by\s+)?\d)", "rose", original, flags=re.I)
    translated = re.sub(r"跃升(?=\s*\d)", "上升", translated)
    return original, translated


def translation_errors(original: str, translated: str) -> list[str]:
    from src.processors.news_selection import chinese_prose, strip_source_prefix

    original = strip_source_prefix(unicodedata.normalize('NFKC', original))
    translated = strip_source_prefix(unicodedata.normalize('NFKC', translated))
    language_ok = chinese_prose(translated)
    errors = attribution_errors(original, translated)
    # A request can follow a quotation as a separate action by the speaker.
    # Translating only the quote loses the request, even if every name matches.
    if (re.search(r"\b(?:as|and|while) (?:he|she|they) (?:also )?call(?:s|ed)? for\b", original, re.I)
            and _reported_name().search(original)
            and not re.search(r"呼吁|敦促|主张|要求|倡议|请求|恳请|求助|寻求|希望|提议", translated)):
        errors.append("advocacy")
    translated = _rental_terms(original, translated, errors)
    translated = _credit_access(original, translated, errors)
    # Release of people is not a product launch. Preserve the rest of the clause,
    # including negation, numbers and entities, for the checks below.
    original = re.sub(r"\breleas(?:e|es|ed|ing)(?=\s+(?:(?:the|a|two|three|\d+)\s+)?(?:suspects?|prisoners?|hostages?)\b)",
                      "person_release", original, flags=re.I)
    # A court ordering somebody to pay is an obligation, not a tentative plan.
    original = re.sub(r"\b(orders?|ordered|requires?|required)(\s+[^.;!?]{1,80}?)\bto\s+(pay)\b",
                      r"\1\2\3", original, flags=re.I)
    # Starting an investigation is a procedural event, not a product launch.
    original = re.sub(r"\blaunch(?:es|ed|ing)?(?=\s+(?:(?:an?|the|broad|new|formal|antitrust|regulatory|criminal|civil|independent|joint|sweeping|comprehensive)\s+){0,3}investigation\b)", "opens", original, flags=re.I)
    translated = re.sub(r"(?:启动|发起)(?=(?:对[^，。；,;]{1,40}的)?(?:广泛|全面|正式|新|反垄断|刑事|民事)?调查)", "展开", translated)
    # Agentic is already an agent concept; a Chinese explanatory AI prefix
    # does not introduce an unrelated acronym. Preserve explicit source AI tokens.
    if re.search(r'\bagentic\b', original, re.I) and not re.search(r'\bAI\b', original):
        translated = re.sub(r'\bAI\s*(?=智能体)', '', translated)
    original, translated = _report_status(original, translated, errors)
    original, translated = _report_predicates(original, translated, errors)
    original, translated = _news_intent(original, translated, errors)
    original = _comparative_cost(original, translated, errors)
    original = normalize_event_text(original)
    translated = normalize_event_text(translated)
    # "Chose not to release" reports a decision. Its infinitive is not a
    # forecast. Keep both the decision and its negative in the same clause.
    decision = r"\b(chose|decided) not to (?=release\b|launch\b)"
    if re.search(decision, original, re.I):
        negative = r"(?<![非没未不])(?:选择|决定)不(?=发布|推出)"
        if not re.search(negative, translated) or re.search(r"(?:没有|并非|不是|并未|尚未)" + negative, translated):
            errors.append("negative_decision")
        original = re.sub(decision, r"\1 not ", original, flags=re.I)
        translated = re.sub(negative, "决定不予", translated)
    # "Sees higher capital spending" is forward guidance. An observation
    # such as "sees signs of ..." does not license a forecast.
    outlook = re.search(r"\bsees?\s+(higher|lower)\s+(?=capital (?:spending|expenditures?)\b|capex\b)", original, re.I)
    if outlook:
        up = outlook[1].lower() == 'higher'
        original = original[:outlook.start()] + ('expects increased ' if up else 'expects lower ') + original[outlook.end():]
        direction = r"增加|上升|增长|提高|上调|加大|更高" if up else r"减少|下降|下调|降低|削减|更低"
        # A second clause may contain "expansion" even if the direction of
        # the spending forecast was omitted. Require it on the metric itself.
        metric = r"(?:资本支出|资本开支|capex)"
        action = rf"{metric}\s*(?:预计|预期|将|会|有所|继续)*\s*(?:{direction})|(?<![不未没])(?:{direction})\s*{metric}"
        spending = re.search(action, translated, re.I)
        if not spending:
            errors.append('spending_direction')
        else:
            clause = re.split(r"[,;。；]", translated[:spending.end()])[-1]
            if not re.search(r"(?<![不未没])(?:预计|预期|将)", clause):
                errors.append('modality')
            phrase = re.sub(r"将(?!会)", "将会", spending[0])
            phrase = re.sub(direction, "增加" if up else "减少", phrase)
            translated = translated[:spending.start()] + phrase + translated[spending.end():]
    bond_offer = r"\bto (?=(?:sell|issue)\b[^;!?\n]{0,75}\bbonds?\b)"
    if re.search(bond_offer, original, re.I):
        offer = r"(?:发售|出售|发行|卖出|发债)"
        if not re.search(r"(?<![不未没])(?:拟|将|计划|预计)[^,;。；未不已]{0,16}" + offer, translated):
            errors.append("bond_offer")
        if not re.search(r"发债|债券|公司债|国债|绿债|企业债|金融债|公债|可转债", translated):
            errors.append("bond_instrument")
        original = re.sub(bond_offer, "will ", original, flags=re.I)
        translated = re.sub(r"将(?!会)(?=[^,;。；]{0,16}" + offer + ")", "将会", translated)
    if re.search(r"\bretail sales\b", original, re.I):
        if not re.search(r"零售额|零售销售", translated):
            errors.append("retail_sales")
        if _retail_exclusions(original) != _retail_exclusions(translated):
            errors.append("retail_exclusions")
        translated = translated.replace("零售额", "零售销售额")
    # An acronym attached to the explicit period is redundant. A standalone
    # ticker called YOY must survive the regular identifier check.
    period = r"\byear[- ](?:over|on)[- ]year\b(?:\s*\(YOY\))?|(?<=%)\s*YOY\b"
    if re.search(period, original, re.I):
        if '同比' not in translated or ('环比' in translated and not re.search(r"\b(?:month|quarter)[- ](?:over|on)[- ](?:month|quarter)\b", original, re.I)):
            errors.append('year_over_year')
        original = re.sub(period, "同比", original, flags=re.I)
        translated = re.sub(r"(同比(?:增长|增加|下降|减少|上升|下滑)?)\s*\(YOY\)", r"\1", translated, flags=re.I)
    original = re.sub(r"\bprofitable\b", "profit", original, flags=re.I)
    # Do not turn a hypothetical past outcome into a profit already earned.
    conditional = r"(?:原本|本来|本)(?:可以|会)|(?:原本|本来)能(?:够)?"
    if re.search(r"\b(?:would|could|might) have\b", original, re.I):
        # “若发布产品，原本可以……” places the conditional after a comma.
        # Bind it to the preceding hypothetical launch, never a later actual decision.
        if re.search(r"\brelease\b[^,;.!?]{0,80}\b(?:would|could|might) have\b", original, re.I):
            translated = re.sub(
                rf"((?:如果|若是?|假如|假使)[^不未没已,;。；]{{0,12}}(?:发布|推出)"
                rf"[^,;。；不未没已]{{0,45}}),\s*(?=[‘“']?(?:{conditional}))",
                r"\1", translated,
            )
        # Check the gain before normalizing the counterfactual for scope.
        if re.search(r"\bwould have been minting money\b", original, re.I):
            gain = r"(?:大赚|赚(?:到)?(?:很多|不少|一大笔|大)钱|赚得盆满钵满|获利丰厚|利润丰厚|带来丰厚利润)"
            if not re.search(rf"(?:{conditional})[‘“']?(?:让[^,;。；不没]{{1,15}})?" + gain, translated):
                errors.append("hypothetical_profit")
            translated = re.sub(gain, "大赚", translated, count=1)
        translated = re.sub(conditional, "可能", translated)
    # Align specific predicates for the feature checks only. A negation or a
    # different product launch elsewhere cannot stand in for the actual verb.
    negative_ownership = r"(?:不|没有|未|没)(?:持有|拥有)"
    if re.search(r"\b(?:does|do)(?: not|n['’]t) own\b", original, re.I):
        if (not re.search(negative_ownership, translated)
                or re.search(r"(?:不是|并非|不能|不会|不)" + negative_ownership, translated)):
            errors.append("ownership")
    elif (re.search(r"[未没不](?:持有|拥有)", translated)
          and not re.search(r"\b(?:own|hold)\b|持有|拥有", original, re.I)):
        errors.append("ownership")
    if re.search(r"\bstarts? assembling\b", original, re.I):
        # Preserve the location, numbers and actor between 开始 and 组装.
        start = r"(?:开始|启动)(?=(?:在[^,;。；不未没]{1,24})?组装)"
        if not re.search(start, translated):
            errors.append("assembly_start")
        translated = re.sub(start, "启动", translated)
    threats = r"\b(threats?) (?:mount(?:s|ed)?\b|increas(?:es?|ed)(?=\s*(?:$|[.,;!?|–—-])))"
    if re.search(threats, original, re.I):
        direction = r"(?:加剧|增加|上升|增长|加大)"
        if not re.search(rf"威胁(?:正在|持续|不断|日益)?{direction}|{direction}的威胁", translated):
            errors.append("threat_direction")
        original = re.sub(threats, r"\1 rise", original, flags=re.I)
    if re.search(r"\\[nr]", translated) and not re.search(r"\\[nr]", original):
        errors.append("serialized_translation_boundary")
    # A shorter trading week is calendar context, not a cut to rates or
    # guidance. Ignore only a reduction tied to the count of trading days.
    if re.search(r"\bholiday[- ]shortened trading week\b", original, re.I):
        translated = re.sub(r"(交易日(?:天数|数量)?)(?:有所)?减少(?=[了]?\s*(?:[。！？，,;；]|$))",
                            r"\1变少", translated)
    original_period, endings = _annual_windows(original)
    target_period, target_endings = _annual_windows(translated)
    if endings != target_endings:
        errors.append("reporting_window")
    if _relative_calendar_periods(original_period) != _relative_calendar_periods(target_period):
        errors.append("relative_calendar_period")
    if re.search(r"\bmake peace with\b", original, re.I) and '和解' in translated:
        errors.append('literal_financial_idiom')
    source_roles = _economic_amount_roles(original)
    output_roles = _economic_amount_roles(translated)
    if source_roles and output_roles and source_roles != output_roles:
        errors.append('economic_amount_role')
    places = _localization_mentions(original)
    # Only explicit source names constrain their localized equivalents. Existing
    # finance conventions (Treasuries -> 美国国债) must not invent an extra
    # source entity merely because the explanatory Chinese includes a country.
    if Counter(places) != Counter(name for name in _localization_mentions(translated) if name in places):
        errors.append('localized_entity_binding')
    if len(set(places)) > 1 and _localized_amount_bindings(original) != _localized_amount_bindings(translated):
        errors.append('localized_amount_binding')
    if document_types(original) != document_types(translated):
        errors.append('document_type')
    if (re.search(r"\bsummary\b|摘要|概要", original, re.I)
            and 'meeting_minutes' not in document_types(original)
            and 'meeting_minutes' in document_types(translated)):
        errors.append('summary_not_minutes')
    # Superlatives with plural subjects must not silently become a single
    # country/company/bank. Require explicit plurality in Chinese for this
    # otherwise ambiguous construction; this is not a universal grammar proof.
    for noun, chinese in {'economies': '经济体', 'companies': '公司|企业', 'banks': '银行',
                          'markets': '市场', 'countries': '国家'}.items():
        if (re.search(r"\b(?:biggest|largest|smallest|leading|major|top)\s+" + noun + r"\b", original, re.I)
                and not re.search(r"(?:各|多|几|数|主要|之一|们|两|三|四|五).{0,12}(?:" + chinese + r")|(?:" + chinese + r").{0,4}(?:之一|们)", translated)):
            errors.append('plural_subject_scope:' + noun)
    if (re.search(r"\b(?:government|sovereign) debt\b.*\b(?:rout|selloff|sell-off|selling)\b", original, re.I)
            and re.search(r"政府债务(?:暴跌|下跌|下降|锐减)", translated)):
        errors.append("bond_price_not_debt_stock")
    # A calendar period does not physically approach a financial asset. Retry
    # this literal headline construction instead of rewriting checked evidence.
    if (re.search(r"\blooms?\b", original, re.I) and
            re.search(r"(?:月|季度|年底|年末)\s*(?:逼近|迫近).{0,20}(?:国债|美债|债券|股票|股市|Treasuries|bonds|stocks)", translated, re.I)):
        errors.append("calendar_market_word_order")
    from src.processors.technical_context import AI_METHODS
    if re.search(r'AI|artificial intelligence|model|人工智能|模型', original + translated, re.I):
        for method, pattern in AI_METHODS.items():
            if bool(re.search(pattern, original, re.I)) != bool(re.search(pattern, translated, re.I)):
                errors.append('technical_method:' + method)
    if re.search(r"safety gaps?", original, re.I) and re.search(r"安全漏洞", translated):
        errors.append("safety_gap_not_vulnerability")
    if re.search(r"(?:in |a )blow to", original, re.I) and re.search(r"(?:^|[，,；;])\s*打击", translated):
        errors.append("economic_impact_not_attack")
    # Preserve the object of a pause/cancellation, not merely the verb/model.
    from src.processors.editorial_evidence import model_status_claim
    if model_status_claim(original) or model_status_claim(translated):
        for scope, pattern in {
            "training": r"\btraining\b|训练",
            "evaluation": r"\bevaluat\w*\b|评估|评测",
            "tool_use": r"tool[- ]use|using tools|工具使用|使用工具",
            "inference": r"\binference\b|推理",
            "release": r"\b(?:release|launch|rollout|deployment)\b|发布|推出|上线|部署",
            "service": r"\b(?:service|API|subscription)\w*\b|服务|API|订阅",
        }.items():
            if bool(re.search(pattern, original, re.I)) != bool(re.search(pattern, translated, re.I)):
                errors.append("status_scope:" + scope)
    if (re.search(r'\blegal (?:costs?|fees?|bills? (?:stack up|mount|pile up))\b', original, re.I)
            and re.search(r'法案|议案|法律草案', translated)):
        errors.append('legal_cost_sense')
    if not language_ok:
        errors.append('not_chinese')
    if _capital_amount_bindings(original) != _capital_amount_bindings(translated):
        errors.append('capital_amount_scope')
    # Remove a duration from the quantity check only after its endpoint
    # and duration have been compared as a pair. All other values stay intact.
    if endings and endings == target_endings:
        original, translated = _annual_windows(original)[0], _annual_windows(translated)[0]
    if _quantities(original) != _quantities(translated):
        errors.append('quantities_or_units')
    bindings = _financial_bindings(original)
    if len(bindings) > 1 and bindings != _financial_bindings(translated):
        errors.append('financial_metric_binding')
    # Full and standalone calendar dates were checked above; their month names
    # must not become modal verbs (May estimates -> 5 月估算).
    for match in reversed(list(_calendar_months(original))):
        original = original[:match.start()] + 'calendar_month' + original[match.end():]
    # Adjectival "paid plans/workflows" describes pricing, not a completed
    # payment. Keep actual "has paid" and monetary transactions untouched.
    original = re.sub(r"(?<!has )(?<!have )(?<!had )\bpaid\s+(?=workflows?\b|plans?\b|services?\b|subscriptions?\b|tiers?\b|features?\b)",
                      "fee_based ", original, flags=re.I)
    # Noun downturns are states, unlike the directional verb "sales slump".
    original = re.sub(r"\b(?:a|the)\s+(?:[\w-]+\s+){0,2}slump\b", "downturn", original, flags=re.I)
    # A dated participial launch is a scheduled event, not an assertion that it
    # has already launched. Scope this to the explicit calendar construction.
    original = re.sub(r"\bLaunching\s+(?=calendar_month\s+\d)", "will launch ", original, flags=re.I)
    # Reported results beating a benchmark are not an uncertain forecast.
    if re.search(r"\b(?:beat\w*|above|exceed\w*).{0,70}(?:expectations|estimates)\b", original, re.I):
        translated = re.sub(r"((?:超过|超出|高于).{0,20})(?:预期|预估)", r"\1市场基准", translated)
    # "Little changed" allows a small move without specifying its direction.
    # Keep exact holds and directional verbs elsewhere independently checked.
    little_changed = re.findall(r"\blittle[ -]changed\b", original, re.I)
    if little_changed:
        near_flat = (r"(?:基本|大致|大体|几乎|近乎)(?:上)?(?:持平|不变)"
                     r"|(?:变动|变化|波动)(?:幅度)?(?:不大|很小|甚微|有限)|几无(?:变动|变化|波动)")
        translated, count = re.subn(near_flat, "变动不大", translated)
        if count != len(little_changed):
            errors.append("change_magnitude")
    for condition, pattern in {
        "until": r"\buntil\b|直到|直至|(?:推迟|延后|延期)至",
        "unless": r"\bunless\b|除非",
    }.items():
        if bool(re.search(pattern, original, re.I)) != bool(re.search(pattern, translated, re.I)):
            errors.append("condition:" + condition)
    for name, pattern in {'negation': _NEGATION, 'modality': _MODALITY, **{k: v for k, v in _EVENTS.items() if k != 'announcement'}}.items():
        source_present = bool(re.search(pattern, original, re.I))
        translated_present = bool(re.search(pattern, translated, re.I))
        if name == 'modality' and re.search(r'\blooms?\b', original, re.I):
            translated_present |= bool(re.search(r'临近|迫近|逼近|将至|面临|迎来', translated))
        if source_present != translated_present:
            errors.append(name)
    for entity, aliases in _ENTITIES.items():
        if any(_contains(original, alias) for alias in aliases) != any(_contains(translated, alias) for alias in aliases):
            errors.append('entity:' + entity)
    if (_claim_entity_order(original) != _claim_entity_order(translated)
            and _claim_entity_order(original, formal_names=True) != _claim_entity_order(translated, formal_names=True)):
        errors.append('entity_order')
    forecast = bool(re.search(r"\bexpecting\b", original, re.I))
    if _scoped_states(original, forecast=forecast) != _scoped_states(translated, forecast=forecast):
        errors.append('event_scope')
    # Preserve identifiers, model names and acronyms literally (including unknown ones).
    # Match versioned model names first and greedily; a grammatical acronym
    # plural must not erase a model suffix (e.g. Claude-3-Sonnet -> Claude-3-Opus).
    # Delimited editorial format labels are ordinary translatable words, not
    # tickers/model names. Remove only this leading syntactic role from the
    # identifier comparison, leaving the immutable source and other checks intact.
    original = re.sub(r'^(?:(?:FULL|EXCLUSIVE|LIVE)\s+(?:INTERVIEW|REPORT|COVERAGE)|BREAKING(?:\s+NEWS)?|JUST\s+IN|EXCLUSIVE)\s*[:：-]\s*', '', original, flags=re.I)
    translated = re.sub(r'^(?:(?:完整|独家|现场)(?:采访|访谈|报道)|突发(?:新闻)?|最新(?:消息)?|快讯|刚刚|独家)\s*[:：-]\s*', '', translated)
    original = _NUMBER.sub(_currency_identifier_text, original)
    translated = _NUMBER.sub(_currency_identifier_text, translated)
    tokens = re.findall(r'\b(?:[A-Za-z]+[-.]\d[\w.-]*|[A-Z]{2,}\d+(?:-[A-Za-z0-9]+)+|[A-Z]{2,}[A-Z0-9-]*s?)\b', original + ' ' + translated)
    identifiers = {token[:-1] if re.fullmatch(r"[A-Z]{2,}s", token) else token for token in tokens}
    location_tokens = {'NEW', 'YORK'} if _contains(original, 'New York') else set()
    aliased_identifiers = {alias for aliases in _ENTITIES.values() if len(aliases) > 1
                          for alias in aliases if re.fullmatch(r'[A-Z]{2,}', alias)}
    # Permit only unambiguous vocabulary equivalents. Tickers, exchange
    # listings, versioned names and unknown codes still require literal matches.
    vocabulary = {"AI": "人工智能", "SME": "中小企业"}
    for identifier in identifiers - {'USD', 'HKD', 'EUR', 'CEO', 'US', 'UK'} - location_tokens - aliased_identifiers:
        if (identifier in vocabulary and _contains(original, identifier)
                and vocabulary[identifier] in translated
                and (identifier != "SME" or re.search(r"\bSMEs\b", original))
                and not re.search(r"[:(]\s*" + identifier + r"\b|\b" + identifier + r"[-.]\w", original)):
            continue
        if _contains(original, identifier) != _contains(translated, identifier):
            errors.append('identifier:' + identifier)
    if len(translated) > max(100, len(original) * 2):
        errors.append('expanded_text')
    return errors
