"""Shared, versioned presentation of verified text across all news sections.

Recognize metadata by its syntax/context. Never infer facts or mutate sources.
Proper-name translations are vocabulary, not issuer-specific cleanup rules.
"""

import re
from dataclasses import asdict, dataclass
from decimal import Decimal

from src.config import HOLDINGS as ACTIVE_HOLDINGS
from src.config import Holding
from src.processors.news_selection import plain_source
from src.processors.presentation_vocabulary import (
    _FINANCIAL_TERMS,
    _LEGAL_NAMES,
    _LOCALIZED_TERMS_V9,
    _LOCALIZED_TERMS_V19,
    _PUBLISHERS,
    COMPANY_DISPLAY_NAMES,
)

# Presentation replay must recognize companies removed from the live portfolio.
HOLDINGS = [*ACTIVE_HOLDINGS, Holding("0700.HK", "腾讯控股", "tencent.com"),
            Holding("9992.HK", "泡泡玛特", "popmart.com")]

PRESENTATION_VERSION = 31
_MEDIA_LABELS_V24 = {label.casefold(): group for group in (
    *_PUBLISHERS.values(),
    ("Forbes", "福布斯"),
    ("Dallas News", "达拉斯新闻"),
    ("New York Post", "纽约邮报"),
    ("The New York Times", "New York Times", "纽约时报"),
    ("The Washington Post", "Washington Post", "华盛顿邮报"),
    ("The Guardian", "卫报"),
    ("The Economist", "经济学人"),
) for label in group}
_SPEAKER_LABELS_V24 = {"Dario Amodei": ("达里奥·阿莫代伊", "达里奥·阿莫迪")}
# Exchange identifiers and listing suffixes are a grammar, independent of issuers.
_EXCHANGES = r"NASDAQ(?:GS|GM|CM)?|NYSE(?:ARCA|AMERICAN)?|AMEX|HKEX|SEHK|LSE|XNAS|XNYS|XHKG|SSE|SZSE|TSX|ASX|TSE|XETRA|EURONEXT"
_QUALIFIED = re.compile(
    r"\s*[（(]\s*(?:(?:"
    + _EXCHANGES
    + r"|股票代码|证券代码|ticker)\s*[:：]\s*[A-Z0-9][A-Z0-9.^-]{0,14}|[A-Z0-9][A-Z0-9-]{0,12}\.(?:HK|L|T|DE|PA|SZ|SS|AX|TO))\s*[)）]",
    re.I,
)
_REVERSED_QUALIFIED = re.compile(
    r"\s*[（(]\s*[A-Z][A-Z0-9.^-]{0,14}\s*[:：]\s*(?:" + _EXCHANGES
    + r"|TW|OTC|OTCQX|OTCQB)\s*[)）]",
    re.I,
)
_PARENS = re.compile(r"\s*[（(]([A-Z][A-Z0-9.-]{0,12})[)）]")
_TEASER = re.compile(
    r"(?:以下|下面)(?:是|为)?(?:你|您|投资者)?(?:需要|应该|值得)?(?:了解|关注|期待|预期)(?:的)?(?:情况|内容|要点|事项)?[。.!?]?$",
    re.I,
)


@dataclass(frozen=True)
class Presentation:
    text: str
    operations: tuple[str, ...]
    version: int = PRESENTATION_VERSION

    def audit(self) -> dict:
        return asdict(self)


def _issuer_key(value: str) -> str:
    value = re.sub(r"\s+", " ", value).strip()
    # Strip suffixes before collapsing whitespace; otherwise " Inc." can become
    # an inseparable part of the issuer key. Repetition covers stacked suffixes.
    while True:
        base = re.sub(
            r"(?:控股|股份|有限公司|公司| Corporation| Incorporated| Inc\.?| Wholesale| [ABC])$",
            "",
            value,
            flags=re.I,
        ).strip()
        if base == value:
            return value.casefold()
        value = base


def _known_bare_listing(match: re.Match, text: str) -> str:
    # Bare acronyms like (AI) or (EPS) are not listings. Require issuer metadata
    # already present in the configured holding, next to that issuer's name.
    symbol = match[1].replace("-", ".")
    for holding in HOLDINGS:
        same_hk = (symbol.isdigit() and holding.ticker.endswith('.HK')
                   and int(symbol) == int(holding.ticker[:-3]))
        if symbol == holding.ticker or same_hk:
            prefix = text[: match.start()].rstrip()
            normalized = _issuer_key(prefix)
            for alias in (holding.name, COMPANY_DISPLAY_NAMES.get(holding.ticker, "")):
                name = _issuer_key(alias)
                before = normalized[: -len(name)] if name else normalized
                if (
                    name
                    and normalized.endswith(name)
                    and (not before or not re.search(r"[a-z0-9]$", before))
                ):
                    return ""
    return match[0]


def _without_wire_promotion(text: str, original: str) -> str:
    """Match a wire's exact issuer before dropping a self-awarded superlative."""
    wire = re.match(
        r"(?P<company>[A-Z][A-Za-z .&-]{1,50}?)(?: \([A-Z]+: [A-Z.]+\))?, "
        r"a (?:leading global|globally leading) [a-zA-Z -]{2,48} company, (?:today )?announced\b",
        original,
    )
    if not wire:
        return text
    return re.sub(
        r"^全球领先的[一-鿿A-Za-z ]{2,32}公司\s*(?=" + re.escape(wire["company"])
        + r"\s*(?:今日|今天)?宣布)", "", text, count=1,
    )


def _compact_shared_background(text: str, original: str) -> str:
    """Keep both market facts when the headline and lead share a trailing clause."""
    fields = original.strip().splitlines()
    if len(fields) != 2:
        return text
    # A headline often uses present tense while its lead uses the past.
    # Require the complete English adjunct twice, allowing only regular -ed.
    title, lead = (re.sub(r"\b([a-z]{4,})ed\b", r"\1", field.strip().casefold()) for field in fields)
    shared = re.search(r"\b(?:as|while|with|amid|before|after) (?:[a-z]+ ){4,18}[a-z]+(?=\.?$)", title)
    if not shared or not re.search(r"\b" + re.escape(shared[0]) + r"(?=$|[.,;]| (?:amid|during)\b)", lead):
        return text
    # Only remove a verbatim, non-quantitative observation. A qualifier,
    # quoted passage or event predicate is not a free-standing background.
    pair = re.match(
        r"(?P<title>[^，。；！？：‘’“”\n]{4,120})，(?P<context>[一-鿿]{8,60})。"
        r"(?P<lead>[^，。；！？：‘’“”\n]{4,120})，(?P=context)(?=。|$)", text,
    )
    if (not pair or not re.search(r"关注|等待|聚焦|留意|观望", pair["context"])
            or re.search(r"若|如果|除非|由于|尽管|虽然|未|不再|不会|可能|预计", pair["context"])
            or re.match(r"若|如若|如果|除非|由于|尽管|虽然|随着|当.+时", pair["title"])):
        return text
    return pair["title"] + "。" + text[pair.start("lead"):]


def present(text: str, *, source_name: str = "", original_text: str = "", _version: int = PRESENTATION_VERSION) -> Presentation:
    text = plain_source(text)
    operations = []

    def record(name, updated):
        nonlocal text
        if text != updated:
            operations.append(name)
            text = updated

    if _version >= 21:
        # The source uses Riyadh both for the city and metonymically for the
        # Saudi-led coalition. Preserve the latter relationship in Chinese.
        record('riyadh_led_coalition', re.sub(r'\s*\bRiyadh\s+领导的', '沙特领导的', text, flags=re.I))
        record('riyadh_city', re.sub(r'\bRiyadh\b\s*(?=的)', '利雅得', text, flags=re.I))
        record('riyadh_city', re.sub(r'\bRiyadh\b', '利雅得', text, flags=re.I))

    if (_version >= 20 and re.match(
            r"^(?:We are|We're|We’re|There are)\s+(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:days?|weeks?|months?)\s+(?:out|away|left)\b",
            original_text, re.I,
    ) and re.search(r'[一-鿿]', text)):
        record('reported_countdown_context', '报道当时称，' + text)

    if _version >= 17 and re.match(r'^(?:一个数字|关键数字|数字一览|One Number|By the Numbers|At a Glance)[:：]', text, re.I):
        from src.processors.event_semantics import EVENTS, MODALITY, NEGATION, event_pattern
        from src.processors.translation_guard import _quantities
        # Remove a repeated standfirst only when the reporting body starts
        # with a configured issuer and repeats all its financial quantities.
        aliases = [h.name for h in HOLDINGS]
        for alias in sorted(aliases, key=len, reverse=True):
            match = re.search(r'(?<![A-Za-z])' + re.escape(alias) + r'(?![A-Za-z])', text, re.I)
            if match and match.start() > 0:
                prefix, body = text[:match.start()], text[match.start():]
                quantities = _quantities(prefix)
                material = NEGATION + '|未|没|不|' + MODALITY + '|' + event_pattern('raise', 'cut', 'fall', 'approval', 'completion', 'acquisition', 'investment')
                metrics = [EVENTS['revenue'], EVENTS['profit'], r'每.{0,7}员工|per employee']
                matching_metric = (any(re.search(pattern, prefix, re.I) for pattern in metrics)
                    and all(not re.search(pattern, prefix, re.I) or re.search(pattern, body, re.I) for pattern in metrics))
                if quantities and not (quantities - _quantities(body)) and matching_metric and not re.search(material, prefix, re.I):
                    record('repeated_standfirst', body)
                    break

    if (_version >= 15 and re.search(r'\bbreak[ -]?even\b', original_text, re.I)
            and re.search(r'\b(?:jobs|payrolls|employment|unemployment)\b', original_text, re.I)
            and not re.search(r'\b(?:profit|revenue|cost|margin)\b', original_text, re.I)):
        record('employment_breakeven', re.sub(r'盈亏平衡(?:点|水平|线)?', '维持失业率稳定所需的月度新增就业量', text))
    if (_version >= 15 and re.search(r':\s*reports?\b', original_text, re.I)
            and re.search(r'[:：]报道[。.]?$', text)):
        record('report_attribution', '据报道，' + re.sub(r'[:：]报道[。.]?$', '', text).rstrip('。'))
    if _version >= 13 and re.search(r'[一-鿿]', text):
        for term, chinese in {'tensor processing unit': '张量处理器', 'bug': '故障'}.items():
            record('technical_term', re.sub(r'\b' + re.escape(term) + r'\b', chinese, text, flags=re.I))
        record('redundant_pressure', re.sub(r'在([^。！？]{1,25})压力下承压', r'受到\1的压力', text))
    if _version >= 6:
        from src.processors.news_selection import strip_source_prefix
        record("publisher_prefix", strip_source_prefix(text))
    if _version >= 8:
        def amount(match):
            multiplier = {'B': Decimal(10), 'M': Decimal(100), 'T': Decimal(10000)}[match[3].upper()]
            value = format(Decimal(match[2].replace(',', '')) * multiplier, 'f')
            if '.' in value:
                value = value.rstrip('0').rstrip('.')
            unit = '万' if match[3].upper() == 'M' else '亿'
            currency = {'$': '美元', 'US$': '美元', 'HK$': '港元', '€': '欧元', '£': '英镑'}[match[1].upper()]
            return value + unit + currency
        record("currency_magnitude", re.sub(r"(US\$|HK\$|\$|€|£)\s*(\d+(?:,\d{3})*(?:\.\d+)?)\s*([BMT])(?![A-Za-z0-9])", amount, text, flags=re.I))
        # Dated navigation labels have no event content. Keep the fact after
        # the colon and its date/currency evidence unchanged.
        record("dated_navigation", re.sub(r"^(?:今日股市|股市今日|Stock Market Today)[，,：:]?\s*(?:(?:\d{4}年)?\d{1,2}\s*月\s*\d{1,2}\s*日|[A-Za-z]+\s+\d{1,2})(?:[，,]\s*\d{4})?\s*[:：]\s*", '', text, flags=re.I))
    # Protect only original Chinese clause separators; spaces introduced by
    # English-name localization may still collapse naturally.
    separator = '\ue000'
    if _version >= 6:
        while separator in text:
            separator += '\ue000'
        if _version == 6:
            text = re.sub(r"(?<=[一-鿿]) +(?=[一-鿿])", separator, text)
    source = plain_source(source_name)
    media_group = _MEDIA_LABELS_V24.get(source.casefold(), ())
    if _version >= 7 and source:
        # A translation can collapse the RSS double-space delimiter. Only remove
        # that tail when the immutable excerpt proves it was publisher metadata.
        raw = plain_source(original_text)
        metadata_tail = re.search(r"(?:\s+[-–—|]\s*|\s{2,})" + re.escape(source) + r"\s*$", raw, re.I)
        if metadata_tail and len(re.findall(re.escape(source), raw, re.I)) == len(re.findall(re.escape(source), text, re.I)):
            record("publisher_tail_from_source", re.sub(r"(?:\s*[-–—|]+\s*|\s+)" + re.escape(source) + r"[。.]?\s*$", "", text, flags=re.I))
        if _version >= 24 and metadata_tail:
            # 仅处理该来源自己的中文尾标。正文中引述的刊名、其他媒体的署名均保留。
            for label in media_group:
                if label.isascii() or len(re.findall(re.escape(source), raw, re.I)) != text.count(label):
                    continue
                name = re.escape(label)
                suffix = rf"(?:\s*[-–—|]+\s*|\s{{2,}})(?:《{name}》|{name})[。.]?\s*$"
                record("publisher_tail_from_source", re.sub(suffix, "", text))
    aliases = {source} if source else set()
    aliases.update(n for group in _PUBLISHERS.values() for n in group
                   if _version < 24 or n.isascii() or group == media_group)
    # Strip only a terminal publisher field, never an attribution in prose.
    for _ in range(4):
        before = text
        for name in sorted(aliases, key=len, reverse=True):
            record(
                "publisher_tail",
                re.sub(
                    r"(?:\s*[-–—|]+\s*|\s{2,})" + re.escape(name) + r"[。.]?\s*$",
                    "",
                    text,
                    flags=re.I,
                ),
            )
        if text == before:
            break
    if _version >= 4 and source:
        # A known publisher following a completed sentence/percentage is footer
        # metadata. Ordinary attribution ("与 Publisher 合作") remains prose.
        record("publisher_tail", re.sub(
            r"(?<=[。.!?！？%％])\s+" + re.escape(source) + r"[。.]?\s*$", "", text, flags=re.I))
    if _version >= 17:
        # All underscore fields must be navigation metadata, never a model ID.
        navigation = r'(?:股市直播|财经|新闻|市场|快讯|动态|资讯|首页|公司|股票|证券)'
        record('navigation_tail', re.sub(r'(?:_' + navigation + r'){2,}([。.]?)$', r'\1', text))
    if _version >= 7:
        text = re.sub(r"(?<=[一-鿿]) +(?=[一-鿿])", separator, text)
    pieces = re.split(r"(?<=[。!?！？])", text)
    tail = pieces[-1].strip() or (pieces[-2].strip() if len(pieces) > 1 else "")
    if tail and _TEASER.fullmatch(tail):
        record("read_on_teaser", text[: text.rfind(tail)].rstrip("。.!? "))
    if _version >= 10:
        # Configured issuer names tolerate typographic hyphen/space variants.
        for holding in HOLDINGS:
            if '-' in holding.name:
                pattern = re.escape(holding.name).replace(r'\-', '[- ]')
                record("issuer_spelling", re.sub(r'(?<![A-Za-z])' + pattern + r'(?![A-Za-z])', holding.name, text, flags=re.I))
        def appositive(match):
            phrase = match[1]
            # Only descriptive corporate appositives, never amounts, dates,
            # negation or event-state clauses. Original text remains in audit.
            if re.search(r'\d|未|不|无|否认|宣布|批准|收购|计划', phrase):
                return match[0]
            return ' ' if phrase.startswith('一家') else '，'
        record("corporate_description", re.sub(r'，((?:一家|这是一家)[^，。；]{3,90}(?:公司|企业|机构|云))，', appositive, text))
    qualified = _QUALIFIED
    if _version >= 11:
        qualified = re.compile(_QUALIFIED.pattern.replace(_EXCHANGES, _EXCHANGES + "|TW|OTC|OTCQX|OTCQB"), re.I)
    def listing_gap(match):
        # 证券代码原本隔开公司名与英文职衔。移除后不要把两词粘在一起。
        if (_version >= 24 and re.search(r"[A-Za-z0-9]$", match.string[:match.start()])
                and re.match(r"(?:CEO|CFO|COO|CTO)(?![A-Za-z])", match.string[match.end():])):
            return " "
        return ""

    record("qualified_listing", qualified.sub(listing_gap, text))
    if _version >= 22:
        # Some wires print an issuer as Microsoft (MSFT:NASDAQ). Remove this
        # listing before company_body elides the repeated issuer name.
        record("qualified_listing", _REVERSED_QUALIFIED.sub(listing_gap, text))
    record("issuer_listing", _PARENS.sub(lambda m: _known_bare_listing(m, text), text))
    if _version >= 4:
        record("issuer_listing", re.sub(r"\s*[（(](\d{4,5})[)）]",
               lambda m: _known_bare_listing(m, text), text))
    for name, short in _LEGAL_NAMES.items():
        name_pattern = re.escape(name)
        if _version >= 11:
            name_pattern = name_pattern.replace(r'\.', r'\.?')
        record(
            "entity_display_name",
            re.sub(r"(?<![A-Za-z])" + name_pattern + r"(?![A-Za-z])", short, text, flags=re.I),
        )
    terms = {**_FINANCIAL_TERMS, **(_LOCALIZED_TERMS_V9 if _version >= 9 else {})}
    if _version >= 19:
        terms.update(_LOCALIZED_TERMS_V19)
    from src.processors.news_selection import chinese_prose
    if _version >= 12 and chinese_prose(text):
        from src.collectors.figures import FIGURES
        display = {'苏妈': '苏姿丰', '皮叉': '桑达尔·皮查伊', '奥特曼': '山姆·奥特曼', '纳德拉': '萨提亚·纳德拉'}
        people = {en: display.get(cn, cn) for cn, _, _, en in FIGURES if re.search('[一-鿿]', cn)}
        terms.update(people)
        if _version >= 24:
            # English word boundaries fail when a full name touches CJK prose.
            # Require the full source name too. Never expand a surname or role.
            for en, cn in people.items():
                name = r"(?<![A-Za-z0-9·'-])" + re.escape(en) + r"(?![A-Za-z0-9·'-])"
                if en and re.search(name, original_text):
                    record("entity_display_name", re.sub(name, cn, text))
            # Chase alone can also be a verb. Only localize the bank in an
            # explicit bank-person possessive, never within JPMorgan Chase.
            if re.match(r"^Chase[’']s Jamie Dimon\b", original_text):
                record("entity_display_name", re.sub(r"^Chase\s*的\s*(?=杰米·戴蒙)", "大通银行的", text))
    for name, translated in terms.items():
        protected = "|".join(re.escape(n) for n in sorted(aliases, key=len, reverse=True))
        pattern = protected + r"|(?P<term>\b" + re.escape(name) + r"\b)"
        record(
            "entity_display_name",
            re.sub(
                pattern,
                lambda m, translated=translated: translated if m.group("term") else m[0],
                text,
            ),
        )
    record(
        "prose_spacing",
        re.sub(
            r"(?<=[一-鿿]) +(?=[一-鿿])",
            "",
            re.sub(r"[ \t]+", " ", re.sub(r"(?<!\d),|,(?!\d)", "，", text)),
        ),
    )
    if _version >= 4:
        # A fully parsed bond-yield record has an identical instrument, tenor,
        # direction, comparison period and extreme. Do not normalize partial
        # matches, qualifiers, forecasts, levels or additional clauses.
        compact = re.sub(r"\s+", "", text).rstrip('。.')
        move = r"攀升至|升至|跌至|降至"
        if _version >= 5:
            # Record highs/lows can also be expressed with neutral reach verbs.
            # Normalize only a complete, unqualified record; the extreme fixes
            # direction. Version 4 replay retains its exact historical rules.
            move += r"|触及|达到"
        record_pattern = (r"(?P<country1>[一-鿿]{2,8})?(?P<tenor>\d+(?:\.\d+)?)年期"
                          r"(?P<country2>[一-鿿]{2,8})?国债收益率"
                          r"(?P<move>" + move + r")(?P<year>\d{4})年以来"
                          r"(?P<extreme>最高|最低)(?:水平)?")
        match = re.fullmatch(record_pattern, compact)
        if match and bool(match['country1']) != bool(match['country2']):
            rising = (match['extreme'] == '最高' if match['move'] in ('触及', '达到')
                      else match['move'] in ('攀升至', '升至'))
            if rising == (match['extreme'] == '最高'):
                country = match['country1'] or match['country2']
                record("bond_record_word_order", country + match['tenor'] + '年期国债收益率'
                       + ('升至' if rising else '降至') + match['year'] + '年以来' + match['extreme'] + '。')
    if _version >= 6:
        text = text.replace(separator, ' ')
    if _version >= 25 and "全球领先的" in text:
        record("wire_promotion", _without_wire_promotion(text, original_text))
    if _version >= 25 and "\n" in original_text:
        record("shared_headline_background", _compact_shared_background(text, original_text))
    return Presentation(text.strip(), tuple(dict.fromkeys(operations)), _version)


def publication_text(text: str, *, source_name: str = "") -> str:
    return present(text, source_name=source_name).text


def _reported_sentence(text: str) -> str:
    """Retain the speaker, role and speech act when the remainder is a fragment."""
    if text.endswith(("。", "？", "！", "?", "!", "…", "”", "’")):
        return text
    return text + "。"


def _independent_statement(body: str) -> bool:
    """只省略主语明确的中性转述。无法确认首分句的主谓结构时，保留报道句。"""
    first = re.split(r"[，,；;：:。！？?!]", body, maxsplit=1)[0]
    if re.match(r"自己|本人|[他她它其我]|该公司|旗下|已|仍|正|曾|未|不|没|将|会|要|拟", first):
        return False
    # 先找显式主语，再看谓语。单独的动词短语不能借用署名充当主语。
    return bool(re.match(r"[^，。；：！？“”]{2,48}?(?:是|有|将|已|正在|目前|仍然|如今|可能|不会|需要|可以)", first))


def _bound_voice_prose(text: str, name: str, original: str, version: int) -> str | None:
    """只整理可从原句复核的完整句式。引号内原样保留，混排间距由邮件统一处理。"""
    speaker = r"(?:" + name + r")\s*"
    known = "|".join(map(re.escape, COMPANY_DISPLAY_NAMES.values()))
    issuer = r"(?P<issuer>[A-Za-z][A-Za-z0-9&.-]{1,35}?|" + known + r")\s*"
    quote = r"(?P<quote>“[^“”\n]{1,80}”)"
    # 署名已经指明谁在说话，听众和判断的限定条件仍是正文的一部分。
    audience = r"(?P<who>(?:国会|议会|董事会|员工|股东|投资者|分析师|记者|媒体|议员|客户|监管机构))"
    told = re.fullmatch(speaker + "告诉" + audience + r"(?P<body>[，：].+)", text)
    if told and re.search(speaker + r"(?:(?:told|tells)\s|告诉)", original, re.I):
        if version >= 26:
            return _reported_sentence(text)
        return f"向{told['who']}表示{told['body']}"

    if version >= 25:
        # A byline alone cannot be the grammatical subject of a warning.
        affiliation = r"(?:[^，。；：！？“”]{0,42}?(?:的|CEO|CFO|CTO|董事长|首席执行官|总裁)\s*)?"
        if (re.fullmatch(affiliation + speaker + r"(?:警告|否认|预计|预测|强调|承认)(?:称)?[，：].+", text)
                and re.search(speaker + r"(?:warns?|warned|denies|denied|expects?|predicts?|stresses|admits?)\b", original, re.I)):
            return _reported_sentence(text)
        # A quoted label followed by an action needs the reporting subject.
        # Retain the complete line rather than extending the quotation.
        label = re.match(affiliation + speaker + r"(?:表示|称|说)[，：]?\s*(?:自己)?"
                         + quote + r"，(?:并|还|但)", text)
        if label and (version >= 26 or not label["quote"].endswith(("了”", "啦”", "。”", "！”", "？”"))):
            return _reported_sentence(text)
    role = issuer + r"(?:CEO|首席执行官)\s*"
    speech = re.fullmatch(r"(?:" + role + r")?" + speaker + r"(?:表示|称|说)[，：]?\s*(?P<body>.+)", text)
    if speech:
        body = speech["body"]
        # 「自己」不能脱离「某某表示」单独领起引语。不能删「自己研发」等实义用法。
        if (version < 26 and re.fullmatch(r"自己" + quote + r"，并[^。？！?!]+。?", body)
                and re.search(speaker + r"(?:says|said) (?:he|she)(?:[’']s| is| was)\s+[‘“\"']", original, re.I)):
            return body[2:].removesuffix("。") + "。"
        # 保留随职衔一起被省略的公司名。原句必须明确写出该公司及其产品。
        company = speech["issuer"]
        product = re.match(r"(?:广泛|全面|正式)?(?:发布|推出|开放)其\s*([A-Z][A-Za-z0-9-]+)", body)
        if (company and product and re.match(
            re.escape(company) + r"\s+(?:\([^()]+\)\s+)?CEO\s+" + speaker +
            r"(?:said|says) (?:a |the )?(?:(?:broad|wide|full|public|official) )?"
            r"(?:release|launch|rollout) of its " + re.escape(product[1]) + r"\b", original, re.I
        )):
            return body.replace("其", company + "的", 1)

        # 先交代动作，再给出对此事的评价。只重排单一行动和完整、无内嵌分句的背景。
        assessment = re.fullmatch(
            r"这是" + quote + r"，" + issuer + r"作为(?P<context>履行[^，。；：]{2,60})的一部分，"
            r"(?P<event>开始[^，。；：！？?!]{2,90})。?", body,
        )
        if assessment and re.match(
            speaker + r"call(?:s|ed)? it\b.+\bas " + re.escape(assessment["issuer"]) + r" start(?:s|ed)?\b",
            original, re.I,
        ):
            if version >= 26:
                facts = "{issuer}{event}，这是{context}的一部分。".format(**assessment.groupdict())
                return facts + text[:speech.start("body")] + "这是" + assessment["quote"] + "。"
            return "{issuer}{event}，这是{context}的一部分，也是{quote}。".format(**assessment.groupdict())

    call = re.fullmatch(quote + r"：\s*" + issuer + r"(?P<role>负责人|首席执行官)\s*" + speaker
                        + r"呼吁(?P<action>[^，。；：！？?!]{2,80})。?", text)
    if version >= 24 and not call:
        call = re.fullmatch(issuer + r"(?P<role>负责人|首席执行官|CEO)\s*" + speaker
                            + r"呼吁(?P<action>[^，。；：！？?!]{2,80})，称" + quote + r"。?", text)
    if call and re.match(
        r"""^[‘“"'].{1,120}[’”"']:\s+""" + re.escape(call["issuer"]) + r" chief " + speaker + r"call(?:s|ed)? for\b",
        original, re.I,
    ):
        return "{issuer}{role}呼吁{action}，称{quote}。".format(**call.groupdict())
    return None


def _reported_voice(text: str, leading: str, name: str, original: str) -> str | None:
    """署名只可替代独立陈述的报道框架。保留发言动作、指代、条件与引语边界。"""
    report = re.fullmatch(
        leading + r"(?P<audience>对[^，。；：:]{1,40})?"
        r"(?P<act>表示|称|说|指出|认为|警告(?:称)?|否认|预计|预测|强调|承认|呼吁|承诺|宣布|写道)"
        r"\s*[：:，,]?\s*(?P<body>.+)", text, re.I,
    )
    if not report:
        if re.match(leading + r"(?:将|把).+(?:称为|视为|形容为).+", text, re.I):
            return _reported_sentence(text)
        return None
    if re.search(r"称|表示|否认|批评|警告|said|warn|denied", report["role"] or "", re.I):
        return text
    if report["audience"] or report["act"] not in ("表示", "称", "说"):
        return _reported_sentence(text)

    body = report["body"].strip()
    if re.match(r"这|那|此举|此事", body):
        # 不能让「这」脱离评价人，成为记者替这件事下的判断。
        return _reported_sentence(text)
    # 仅当原句和译句同为整段直接引语时，才让引语独立出现。
    # 不能把词组、引语以外的承诺或记者补充的背景放进引号，也不改人称。
    speaker = r"(?<![A-Za-z])(?:" + name + r")\s*"
    said = speaker + r"(?:(?:says?|said)\b|表示|说|称)\s*[,，:：]?\s*"
    direct = re.fullmatch(
        said + r"""(?:“[^“”\n]+”|"[^"\n]+"|‘[^‘’\n]+’)[.。!?！？]?""", original, re.I,
    )
    quoted = re.fullmatch(r'(?:“([^“”\n]+)”|"([^"\n]+)")([。！？]?)', body)
    if direct:
        return body if quoted else _reported_sentence(text)
    if quoted:
        # 只有译文给整段转述套了引号。还原为报道句，保留原有的每个字及发言者。
        if re.search(said, original, re.I) and not re.search(r"""[“‘"「『]|(?<!\w)'""", original):
            head = text[:report.end("act")]
            clause = quoted[1] or quoted[2]
            if quoted[3] and not clause.endswith(("。", "？", "！")):
                clause += quoted[3]
            return _reported_sentence(head + "，" + clause)
        return _reported_sentence(text)
    if re.search(r'[“”"]', body):
        return _reported_sentence(text) if re.search(said, original, re.I) else None

    # 省略主语的动作、代词回指和带条件的推测必须读得出是谁的判断。
    # 来源是局部引语而译文没有对应引号时，不据此推断指代。
    if re.search(r"""[“‘"]""", original):
        return None
    if re.search(said + r"(?:that\s+)?(?:I|we|he|she|they)\b", original, re.I):
        return _reported_sentence(text)
    qualified = re.search(
        r"如果|假如|若|除非|只要|只有|即使|一旦|前提|条件下|取决于|可能|或将|有望|恐怕|预计|预期|"
        r"预测|不排除|尚未|未必|不会|并非|并未|无法|据称", body,
    )
    if qualified or not _independent_statement(body):
        return _reported_sentence(text)
    return None


def voice_text(text: str, person: str, *, binding: dict | None = None, _version: int = PRESENTATION_VERSION) -> str:
    from src.collectors.figures import FIGURES

    # Alias data identifies the speaker; neutral-attribution grammar is shared.
    aliases = {
        "纳德拉": ("萨提亚·纳德拉",),
        "苏妈": ("苏姿丰",),
        "皮叉": ("桑达尔·皮查伊",),
        "奥特曼": ("山姆·奥特曼",),
        "巴菲特": ("沃伦·巴菲特",),
    }
    names = next(
        ({cn, en, *aliases.get(cn, ())} for cn, _, _, en in FIGURES if person in {cn, en}), {person}
    )
    if not person:
        return text
    bound = (_version >= 16 and isinstance(binding, dict) and binding.get('person') == person)
    if (_version >= 24 and bound and binding.get("kind") == "named_speech"
            and person in _SPEAKER_LABELS_V24 and isinstance(binding.get("excerpt"), str)
            and re.search(r"\b" + re.escape(person) + r"\b", binding["excerpt"], re.I)):
        names.update(_SPEAKER_LABELS_V24[person])
    if bound and binding.get('kind') == 'resolved_surname':
        full = str(binding.get('full_name', ''))
        if full in names and ' ' in full:
            names.add(full.rsplit(' ', 1)[-1])
    name = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    if _version >= 28 and bound:
        from src.processors.signed_voice import signed_text

        original = binding.get("excerpt") or ""
        # Retain a verified product owner or place a verified assessment
        # after its antecedent. Never substitute an employer for the speaker.
        if original and ("发布其" in text or "推出其" in text or "开放其" in text or "作为履行" in text):
            text = _bound_voice_prose(text, name, original, _version) or text
        return signed_text(text, person, binding=binding, _version=_version)
    if _version >= 23 and bound and isinstance(binding.get('excerpt'), str) and binding['excerpt']:
        prose = _bound_voice_prose(text, name, binding['excerpt'], _version)
        if prose is not None:
            return prose
    role = r"(?P<role>(?:[^，。；:：!?]{1,50}?\s*)?(?:CEO|CFO|CTO|首席执行官|董事长|总裁)\s*)?"
    # Parenthesized local-script spelling may accompany an exact known name.
    spelling = r"(?:\s*[（(][가-힣ぁ-ゟ゠-ヿ· ]{2,20}[)）])?"
    leading = "^" + role + "(?:" + name + ")" + spelling + r"\s*"
    if (_version >= 26 and bound and binding.get("kind") in ("named_speech", "resolved_surname")
            and isinstance(binding.get("excerpt"), str) and binding["excerpt"]):
        # A subsequent action needs its subject even when the source opens
        # with a fragment of quoted speech or uses a different reporting verb.
        if (_version >= 27 and re.match(leading + r"(?:称|说|表示|指出)", text, re.I)
                and re.search(r"[，。；](?:并|还|又|也|随后|同时)?(?:呼吁|承诺|要求|敦促|警告|宣布|提议|建议|决定|拒绝)", text)):
            return _reported_sentence(text)
        prose = _reported_voice(text, leading, name, binding["excerpt"])
        if prose is not None:
            return prose
    if bound:
        # The name is redundant with the byline, but warning/denial/expectation
        # is part of the claim. Keep that speech act verbatim. Surnames require
        # the same-source identity proof, never a configured search alias.
        speech = re.match(leading + r'(?P<body>(?:警告|否认|预计|预测|强调|承认)(?:称)?[^。]{6,}.*)$', text, re.I)
        if speech and not re.search(r'称|表示|否认|批评|警告|said|warn|denied', speech.group('role') or '', re.I):
            return speech['body']
    if _version >= 14:
        pieces = re.split(r'\s*——\s*|\s+[—–]\s+', text, maxsplit=1)
        if len(pieces) == 2:
            background, speech = pieces
            price = re.match(r'^(?P<issuer>[A-Za-z][A-Za-z .&-]{0,35}|[一-鿿]{2,12})\s*股价', background)
            if price and re.match(leading + r'(?:表示|认为|指出|称|说)', speech):
                body = voice_text(speech, person, binding=binding, _version=_version)
                if body != speech:
                    if body.startswith('公司'):
                        body = price['issuer'].strip() + body[2:]
                    # Preserve numerical/deal context, but lead with the speech.
                    has_context = re.search(r'投资|收购|协议|合同|之后|此前|后', background)
                    return body.rstrip('。') + ('（背景：' + background.rstrip('。') + '）' if has_context else '')
    if _version >= 6:
        # Topic prefixes stay visible; only an exact configured speaker and a
        # neutral reporting verb are elided. Addressed audiences stay in prose.
        topic, separator, rest = text.partition("：")
        if separator and not re.search(r"称|表示|说|否认|警告|said|says|warn", topic, re.I) and re.match(leading, rest.strip(), re.I):
            return topic + separator + voice_text(rest.strip(), person, binding=binding, _version=_version)
        addressed = re.match(leading + r"(?P<audience>对[^，。；：:]{1,40})(?:表示|说|称)\s*[：:]?\s*(?P<body>.+)$", text, re.I)
        if addressed and not re.search(r"称|表示|否认|批评|警告|said|warn|denied", addressed.group("role") or "", re.I):
            return addressed['audience'] + '表示：' + addressed['body']
    match = re.match(leading + r"(?:表示|认为|指出|称|说)\s*[：:，,]?\s*(.+)$", text, re.I)
    if not match:
        match = re.match(leading + r"((?:将|把).*(?:称为|视为|形容为).+)$", text, re.I)
    if not match:
        return text
    if re.search(r"称|表示|否认|批评|警告|said|warn|denied", match.group("role") or "", re.I):
        return text
    body = match[2].strip()
    if len(body) < 6 or re.match(r"[了过着的：:，,。]|赞|之为|为|作|呼|号|服|出|到", body):
        return text
    return body


def company_body(text: str, ticker: str, *, _version: int = PRESENTATION_VERSION) -> str:
    """Remove only a leading issuer repeated by the verified company label."""
    holding = next((h for h in HOLDINGS if h.ticker == ticker), None)
    if not holding:
        return text
    aliases = {holding.name, _issuer_key(holding.name), COMPANY_DISPLAY_NAMES.get(ticker, '')}
    if _version >= 11:
        aliases.add(ticker)
    # Issuer-name vocabulary only; never product names, executives or relevance keywords.
    aliases.update({'GOOG': ('Google', 'Alphabet'), 'TSM': ('TSMC', '台积电', '台積電'),
                    'AXP': ('Amex',)}.get(ticker, ()))
    for name, short in _LEGAL_NAMES.items():
        if short in aliases:
            aliases.add(name)
    for alias in sorted(filter(None, aliases), key=len, reverse=True):
        pattern = re.escape(alias).replace(r'\-', '[- ]')
        match = re.match(pattern + (r'(?![A-Za-z])' if alias.isascii() else ''), text, re.I)
        if match:
            body = text[match.end():].lstrip(' ：:，,│|')
            if _version >= 11:
                # Legal suffixes are part of the issuer, not a new subject.
                body = re.sub(r'^(?:Inc|Corp|Corporation|Incorporated|Ltd|Limited|LLC)\.?(?![A-Za-z])\s*', '', body, flags=re.I)
                # Keep ownership/modifier and coordinated subjects intact.
                if re.match(r"的|旗下|支持的|投资的|和|与|及|['’]s\b", body):
                    return text
            # 品牌、子公司及产品名可能共享公司简称。中文没有词界，只有明确
            # 的分隔符或后接谓语才能确定名称结束，不能从长名称中截掉短前缀。
            if (_version >= 26 and not re.match(r"\s*[：:，,│|]", text[match.end():])
                    and not re.match(
                        r"于|在|从|自|因|对|被|由|将|已|正|拟|计划|预计|宣布|表示|称|发布|推出|"
                        r"扩大|增加|减少|调整|上调|下调|收购|出售|投资|签署|达成|获得|完成|"
                        r"开始|停止|暂停|恢复|面临|遭遇|回应|否认|披露|报告|同意|决定|确认|启动", body,
                    )):
                return text
            # Possessive subjects must remain explicit (e.g. Google's supplier).
            if len(body) >= 6 and not re.match(r"的|['’]s\b", body):
                return body
    return text


def independent_company_update(text: str, company: str) -> tuple[str, str] | None:
    """Only split a complete background sentence followed by a fresh explicit subject."""
    first, stop, second = text.partition("。")
    second = second.strip()
    if (not stop or len(first) < 6 or not company or not second.startswith(company)
            or "。" in second.rstrip("。") or re.search(r"[“”「」！？：]|据称|据悉|据报道|消息|传闻|否认|不实|如果|除非|取决于", first)):
        return None
    action = second[len(company):].lstrip()
    if not re.match(r"(?:现已|已|正式|首次|又|还)?(?:宣布|确认|签署|发布|推出|上调|下调|完成|开始|暂停|撤回|取消|停止|批准|获得|披露)", action):
        return None
    if re.search("该|此举|上述|相关|这项|这笔|其后|随后|同一|由此|对此|为此", action):
        return None
    return first + stop, second


def macro_context_text(text: str, antecedent: str) -> str:
    """Elide only an exact repeated causal subject, retaining all new context."""
    prefix = antecedent + '，因'
    if 8 <= len(antecedent) <= 100 and text.startswith(prefix):
        return '相关背景是' + text[len(prefix):]
    reverse = re.fullmatch(r'(?:由于|因为|因)(.+)，' + re.escape(antecedent) + r'[。.]?', text)
    if 8 <= len(antecedent) <= 100 and reverse:
        return '相关背景是' + reverse[1]
    if 8 <= len(antecedent) <= 100 and text.rstrip('。.').endswith('，' + antecedent):
        return re.sub(r'^(?:随着|由于|因为|鉴于|因)', '', text.rstrip('。.')[:-(len(antecedent) + 1)])
    return text


def replay_presentation(validated: str, row: dict) -> str:
    """Replay the exact transformation contract used by the publication."""
    version = row.get("presentation_version")
    if version in (1, 2):
        from src.processors.legacy_news_presentation import publication_text as old_text
        from src.processors.legacy_news_presentation import voice_text as old_voice

        output = old_text(validated, source_name=str(row.get("source_name", "")))
        return (
            old_voice(output, str(row.get("presentation_speaker", ""))) if version == 2 else output
        )
    if version == 3:
        output = present(validated, source_name=str(row.get("source_name", "")), _version=3).text
        return voice_text(output, str(row.get("presentation_speaker", "")), _version=version) if row.get("presentation_speaker") else output
    if version in (4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, PRESENTATION_VERSION):
        output = present(validated, source_name=str(row.get("source_name", "")), original_text=str(row.get("excerpt", "")), _version=version).text
        if version >= 18 and row.get('source_kind') == 'analysis':
            output = '作者分析：' + output
        if version >= 13 and row.get('macro_context_antecedent'):
            output = macro_context_text(output, row['macro_context_antecedent'])
        if version >= 10 and row.get("presentation_company"):
            output = company_body(output, row["presentation_company"], _version=version)
            if version >= 31 and row.get("company_repeated_prefix"):
                update = independent_company_update(output, " / ".join(row.get("presentation_companies", [])))
                if update and update[0] == row["company_repeated_prefix"]:
                    output = update[1]
        return (
            voice_text(output, str(row.get("presentation_speaker", "")), binding=row.get('speaker_attribution'), _version=version)
            if row.get("presentation_speaker")
            else output
        )
    return validated
