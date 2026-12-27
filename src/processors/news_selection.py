"""Reject reproducible editorial noise before asking a model to rank news."""

import html
import re
from datetime import date, datetime

from src.processors.announcement_context import action_context, requires_action_context
from src.processors.editorial_evidence import digest_navigation, editorial_issue, status_has_scope
from src.processors.event_semantics import document_types, has_event
from src.processors.excerpt_policy import (
    choose_company_excerpt,
    measured_change,
    promotional_announcement,
)
from src.processors.html_safe import strip_all_tags
from src.processors.technical_context import (
    context_allows,
    contextual_excerpt,
    needs_institution_context,
    needs_technical_context,
)

# RSS sometimes joins a promotional standfirst directly to a wire dateline.
# The reporting sentence after the dateline remains an exact source substring.
_WIRE_DATELINE = re.compile(
    r'(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?'
    r'|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
    r'\.?\s+\d{1,2},?\s+\d{4}\s*(?:\((?:GLOBE NEWSWIRE|BUSINESS WIRE|PR NEWSWIRE)\))?'
    r'\s*(?:--|—{1,2})\s*', re.I)


def reporting_text(text: str) -> str:
    """Drop a wire dateline/standfirst, never rewrite the reporting sentence."""
    text = strip_source_prefix(plain_source(text))
    slash_wire = re.match(r"^[A-Z][A-Z .,’\'-]+ / [A-Za-z ]*(?:Newswire|Wire) / [A-Za-z]+ \d{1,2}, \d{4} /\s*", text)
    if slash_wire:
        return text[slash_wire.end():].strip()
    dateline = _WIRE_DATELINE.search(text[:600])
    if dateline and re.search(
            r"(?:^|(?<=[a-z]))[A-Z][A-Z .'-]{1,45},\s*(?:[A-Z][A-Za-z .'-]{1,30},\s*)?$",
            text[:dateline.start()]):
        return text[dateline.end():].strip()
    return text


def strip_source_prefix(text: str) -> str:
    """Remove a masthead or a fused heading only at the start of a report."""
    # A flattened heading can join the first company name in an RSS summary.
    # Require the adjacent company and ticker. Never guess split decimals.
    text = re.sub(r"^(?:Key Takeaways|要点[：:]\s*)(?=[A-Z][a-zA-Z&-]+\s*[（(][A-Z]{1,6}(?::[A-Z]{2,8})?[）)])", "", text)
    return re.sub(r"^(?:https?://)?(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?:/[\w/-]*)?\s*(?:--|—|–|\|)\s*", "", text).strip()


def plain_source(text: str) -> str:
    # Decode before stripping, then escape only once at final HTML construction.
    for _ in range(2):
        text = html.unescape(text or '')
    return strip_all_tags(text).strip()


def sentences(text: str) -> list[str]:
    text = reporting_text(text)
    # Split only where the next sentence begins; keep decimal points, initials,
    # month abbreviations and company suffixes within their complete sentence.
    return [s.strip() for s in re.split(r"(?<=[。！？])|(?<=[.!?])\s+(?=[A-Z])|\s+[—–]\s+(?=Here[’']s\b)", text) if s.strip()]


def complete_excerpt(text: str, source_name: str = '') -> bool:
    """Reject observable RSS truncation; source-field boundaries are not sentences."""
    text = plain_source(text).strip()
    if any(text.count(left) != text.count(right) for left, right in (('(', ')'), ('（', '）'), ('[', ']'))):
        return False
    # A trailing bare reduplicated Chinese modifier is an observable cut-off,
    # even when the RSS producer omitted its ellipsis. Keep complete sentences.
    if re.search(r'(?:^|[。！？])\s*([\u4e00-\u9fff])\1\s*[。！？]?\s*$', text):
        return False
    # Flattened publisher footnotes are not financial quantities. Do not guess
    # away the number: reject this excerpt and select another complete source.
    if re.search(r'\b(?:worldwide|locations|merchants|customers)[1-9](?=[,.;:]|$)', text, re.I):
        return False
    if source_name:
        text = re.sub(r'(?:\s+[-–—|]\s*|\s{2,})' + re.escape(source_name) + r'\s*$', '', text, flags=re.I)
    tail = text.rstrip('。.!！?？ ”’"\'')
    # Paid standfirsts can end mid-word without an ellipsis. Do not guess the
    # missing predicate, or publish a short untranslated tail as Chinese prose.
    if re.search(r'\b(?:revenue|income|profits?|earnings|sales|growth)\s+[a-z]{1,2}$', tail) and not re.search(r'\bup$', tail):
        return False
    if re.search(r'[一-鿿].*\s[a-z]{1,2}$', tail) and not re.search(r'\d\s*(?:nm|mm|cm|km|kg|ms|ml)$', tail):
        return False
    # A possessive cut off at the feed boundary is not a closing quotation.
    # Keep genuine quoted sentences and names with an internal apostrophe.
    if (re.search(r"[A-RT-Za-rt-z0-9]['’]\s*[.!?。]?\s*$", text)
            and not re.search(r"(?<![\w])['‘]", text)):
        return False
    if re.search(r'(?:\.{3}|…|\[\s*…\s*\])\s*[。.!！?？”’"\']*$', text):
        return False
    text = text.rstrip('。.!！?？ ”’"\'')
    if re.match(r"^[,，;；]|^(?:Inc|Corp|Ltd|LLC)\.?\s", text, re.I):
        return False
    return bool(text) and not bool(re.search(
        r'(?:\.{3}|…|\[\s*…\s*\]|read more)$|以.{1,80}为$|(?:用于|包括|以及|基于|关于)$'
        r'|\b(?:is expected to|plans to|according to|including|such as)$', text, re.I))


def chinese_prose(text: str) -> bool:
    # Company names/acronyms may remain Latin. A token "原文" attached to a full
    # English sentence must not qualify it as a Chinese article.
    chinese = len(re.findall(r'[一-鿿]', text))
    latin_words = len(re.findall(r'\b[A-Za-z]{2,}\b', text))
    # Proper names and acronyms may stay Latin; ordinary English predicates
    # cannot turn into Chinese merely by translating the noun before them.
    if any(not m[0].isupper() for m in re.finditer(r'\b(?:dropped|climbed|fell|rose|grew|declined|increased|falls|rises|raises|cuts|reports|buys|sells|said|says|warned|warns|expects|expected|announced|launches|launched|acquired|plans|will|would|could|should|was|were|is|are|has|have|not)\b', text, re.I)):
        return False
    return chinese >= 2 and chinese >= latin_words


_PRICE_EDITORIAL = re.compile(
    r'(?:stock|shares?).*(?:best|worst|strongest|weakest).*(?:day|week|month|quarter|year)|股价.*(?:最佳|最差|最好|最坏).*表现'
    r'|which.*(?:stock|buy)|better stock|stock.*(?:to buy|worth buying)|undervalued.*(?:view|compelling)'
    r'|(?:stock|shares?|\([A-Z]+\)).*(?:is up|is down|holds flat|rises?|falls?|climbs?|advances?|declines?|rall(?:y|ies)|surges?|jumps?|slumps?|edges? (?:higher|lower))'
    r'|wish you (?:had )?bought|regret not buying|unloved .*stock|别错过|后悔没买'
    r'|\bhits? (?:a )?(?:new |record )?(?:all.time|record) high|\bmarket cap(?:italization)? (?:hits?|reaches?)'
    r'|哪.*股票|值得买|股价.*(?:上涨|下跌|飙升)', re.I)
_BUSINESS_FACT = re.compile(
    r'\b(?:reported?.*(?:results|earnings|revenue)|earnings|revenue|sales|renew\w*.*(?:licen\w*|agreement)'
    r'|partner(?:s|ed|ing)? with|(?:plans?|will|agrees? to) invest|announced|introduc\w*|appoint\w*|acqui\w*|merger|launch\w*'
    r'|(?:secur\w*|sign\w*)\b.{0,50}\b(?:supply\s+)?contracts?\b'
    r'|(?:updates?|updated|changes?|changed|revises?|revised|restricts?|restricted)\b.{0,65}(?:operating system|software|privacy|permissions?|pricing|fees|terms|data access|access to data)'
    r'|updates?\b.{0,50}\b(?:notify|alert|inform)\b.{0,30}\b(?:users|customers)'
    r'|(?:prepares?|preparing|plans?)\b.{0,65}\b(?:product|smart.home|software|device|platform)\b.{0,30}\b(?:launch|expansion|release)'
    r'|(?:suppl(?:y|ies|ying)|lease|buy and lease)\b.{0,65}\b(?:chips?|hardware|equipment|compute|capacity)\b'
    r'|(?:set up|establish\w*)\b.{0,60}\b(?:financing|special purpose vehicle)\b'
    r'|(?:paus\w*|cancel\w*).*(?:training|evaluation|launch)|settlement|lawsuit|litigation|patent verdict|court ruling|appeal|data cent(?:er|re)|cloud.*(?:infrastructure|capacity)|dividend|buyback)\b'
    r'|业绩|营收|利润|投资|发布|任命|续签|收购|并购|结算|分红|回购'
    r'|(?:更新|修改|调整|限制).{0,30}(?:操作系统|软件|隐私|权限|收费|定价|服务条款|数据访问)', re.I)

def business_fact(text: str) -> bool:
    """Use the same event families as translation and long-term watchpoints."""
    return bool(_BUSINESS_FACT.search(text) or _OPERATING_EVENT.search(text) or has_event(
        text, 'launch', 'approval', 'completion', 'acquisition', 'investment', 'announcement'))


def analyst_opinion(text: str) -> bool:
    """Broker ratings/targets are opinions, regardless of broker or issuer."""
    return bool(re.search(
        r"\b(?:tactical ideas list|top picks?|upside potential|price targets?|target prices?|overweight|underweight|outperform|underperform|buy rating|sell rating|hold rating)\b"
        r"|(?:analysts?|brokerage|broker)\b.{0,80}\b(?:ratings?|upgrades?|downgrades?)\b"
        r"|目标价|(?:分析师|券商).{0,50}评级|(?:增持|减持|买入|卖出|中性|跑赢大盘|跑输大盘)评级", text, re.I))


def source_boilerplate(text: str) -> bool:
    return bool(re.search(r"(?:copy|slides?|presentation).{0,100}(?:posted|available).{0,60}(?:website|relations)"
                          r"|(?:点击|访问).{0,30}(?:网站|全文)|(?:幻灯片|副本).{0,60}(?:发布|网站)", text, re.I))


_PROGRAM_METADATA = re.compile(
    r"\b(?:today['’]s |our |this (?:week|episode)['’]s )?(?:guests?|panelists?|speakers?)\s+(?:are|include|today|:)"
    r"|\b(?:brings? you|tune in|watch live|join us).{0,100}\b(?:news|analysis|show|program|episode)\b"
    r"|(?:本期|今日|节目|本场)(?:嘉宾|主持人)|嘉宾(?:名单|包括|：)", re.I)


def program_metadata(item, text: str) -> bool:
    """Reject broadcast credits, including fragments cut off after company suffixes.

    Match the original metadata sentence, not a publisher or a person's name.
    A separate reported statement or the article's factual headline survives.
    """
    if re.search(r'\b(?:speaks|spoke|talks|talked)\s+with\b.{0,100}\bon\b.{0,80}(?:["“]|program|programme|show)', text, re.I):
        return True
    if _PROGRAM_METADATA.search(text):
        return True
    for key in ("summary", "snippet", "source_body"):
        raw = plain_source(str(getattr(item, key, "") or ""))
        # Protect initials and corporate/title abbreviations only while locating
        # sentence boundaries; offsets and evidence remain original substrings.
        protected = re.sub(r"\b(?:Inc|Corp|Ltd|Dr|Mr|Mrs|Ms|Prof)\.|\b[A-Z]\.",
                           lambda m: m[0].replace('.', '\uff0e'), raw)
        start = 0
        for boundary in re.finditer(r"(?<=[。！？])|(?<=[.!?])\s+(?=[A-Z])|$", protected):
            sentence = raw[start:boundary.start()]
            if text and text in sentence and _PROGRAM_METADATA.search(sentence):
                return True
            start = boundary.end()
    return False


def navigation_headline(text: str) -> bool:
    """An article promising reasons/tips is navigation, not those facts."""
    if re.match(r"(?:What|Here['’]s what|Here is what) (?:this|that|it) (?:(?:actually|really) )?means(?: for\b|[.?!]|$)|(?:这|那)(?:对.{1,40})?(?:实际|究竟|到底)?意味着什么", text, re.I):
        return True
    interview_topic = re.search(r"\b(?:Chair|Secretary|Minister|CEO|Economist)\s+(?:[A-Z][A-Za-z.]*\s+){0,3}on\s+[^:：!?]+$", text)
    if interview_topic and not re.search(r'[“”"‘’]|\b(?:says|said|warns|expects)\b', text, re.I):
        return True
    return bool(re.search(
        r"^\s*(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:reasons?|ways?|things?|tips?)\b"
        r"|(?:的|有)[一二三四五六七八九十\d]+个(?:原因|理由|要点|方法)[。.!！?？]?\s*$", text, re.I))


def noun_fragment(text: str) -> bool:
    """Reject observable nominal titles, not the absence of a known verb.

    Event dictionaries are intentionally incomplete. An unfamiliar predicate
    must never by itself turn a complete source sentence into a fragment.
    """
    text = re.sub(r"\s+[-–—|]\s+[^|]+$", "", plain_source(text)).strip().rstrip('.。')
    product = r"(?:agents?|platforms?|models?|tools?|apps?|devices?)"
    # Bare product headings: a proper-name owner plus nominal modifiers, ending
    # at the product noun. No arbitrary trailing words are swallowed as nouns.
    owner = r"[A-Z][\w.-]*(?:\s+[A-Z][\w.-]*)?"
    modifiers = r"(?:(?:new|latest|AI|expense|corporate|digital|mobile|enterprise|software)\s+){0,5}"
    nominal = r"(?:new|latest|AI|expense|corporate|digital|mobile|enterprise|software)\s+"
    prefix = owner + r"(?:['’]s\s+|\s+(?i:" + nominal + "))"
    bare = prefix + modifiers + product
    if re.fullmatch(bare, text, re.I):
        # Case-sensitive proper-name owner, case-insensitive nominal tail.
        return bool(re.fullmatch(prefix + r"(?i:" + modifiers + product + ")", text))
    # Possessive product headings with a short title-case purpose phrase.
    # Lowercase/open-ended tails remain candidates for the normal evidence gate.
    purpose = r"[A-Z][\w-]*(?:\s+(?:[A-Z][\w-]*|and|of)){0,3}"
    return bool(re.fullmatch(prefix + r"(?i:" + modifiers + product + r" for)\s+" + purpose, text))


_RATING_SERVICE = re.compile(
    r"(?:Moody[’']?s|穆迪).*(?:affirms?|upgrades?|downgrades?|cuts?|lifts?|上调|下调|确认|维持).*?(?:ratings?|评级|outlook|展望)", re.I)
_PARTNER_PROMOTION = re.compile(
    r'\b(?:inner circle|partner of the year|partner award|partner status|partner designation)\b'
    r'|合作伙伴(?:奖|称号|认证)|年度合作伙伴|内圈奖', re.I)

# Price colour or an award in the same headline must not erase an actual
# operating announcement. Require an event/metric relation, not a company name.
_OPERATING_EVENT = re.compile(
    r'\b(?:reports?|reported|raises?|raised|cuts?|cut|announces?|announced)\b.{0,60}'
    r'\b(?:earnings|revenue|profit|cash flow|guidance|dividend|buyback|acquisition)\b|'
    r'\b(?:signs?|signed|renews?|renewed|wins?|won)\b.{0,45}\b(?:contract|agreement)\b|'
    r'\b(?:bought|purchased|acquired)\b.{0,45}\d.{0,30}\bshares?\b|'
    r'(?:公布|发布|上调|下调).{0,20}(?:业绩|营收|利润|指引|分红)|'
    r'(?:签署|续签|获得).{0,20}(?:合同|协议)', re.I)



_PROMO_PROSE = re.compile(
    r"^move over[,，]|^让开[，,]|^why (?:it|this|that) (?:could|may|might|matters)|为何.*(?:股票|重要)|为什么.*(?:股票|重要)", re.I)
_ROUNDUP = re.compile(r"\b(?:voices|week(?:ly)? (?:review|roundup)|news roundup|highlights of the week)\b|本周(?:综述|声音|盘点)|回购(?:集合|汇总|一览)|(?:buyback|repurchase).*(?:roundup|round-up|round up)", re.I)


def promotional_prose(text: str) -> bool:
    return any(_PROMO_PROSE.search(part) for part in sentences(text))


def company_fact_matches(text: str, ticker: str) -> bool:
    """Roundup titles are not a single holding's report. Keep a scoped sentence."""
    if _ROUNDUP.search(plain_source(text)):
        return False
    from src.collectors.company_news import _RELEVANCE_KEYWORDS
    from src.config import HOLDINGS

    aliases = list(_RELEVANCE_KEYWORDS.get(ticker, []))
    aliases.extend(h.name for h in HOLDINGS if h.ticker == ticker)
    aliases.extend({'0700.HK': ['腾讯', 'Tencent'], '9992.HK': ['泡泡玛特', 'POP MART']}.get(ticker, []))
    scope = re.split(r'其中|among them', plain_source(text), flags=re.I)
    if len(scope) > 1 and not any(scope[-1].strip().lower().startswith(alias.strip().lower()) for alias in aliases):
        return False
    return bool(aliases and any(plain_source(text).lower().startswith(alias.strip().lower()) for alias in aliases))


def holding_in_excerpt(text: str, ticker: str) -> bool:
    """A published passage must itself name its assigned holding."""
    from src.collectors.company_news import _RELEVANCE_KEYWORDS
    from src.processors.presentation_vocabulary import COMPANY_DISPLAY_NAMES

    aliases = [*_RELEVANCE_KEYWORDS.get(ticker, []), COMPANY_DISPLAY_NAMES.get(ticker, '')]
    return any(alias.strip() and re.search(
        (r"(?<![A-Za-z0-9])" if re.match(r"[A-Za-z0-9]", alias.strip()) else '')
        + re.escape(alias.strip())
        + (r"(?![A-Za-z0-9])" if re.search(r"[A-Za-z0-9]$", alias.strip()) else ''), text, re.I)
        for alias in aliases)


def dependent_excerpt(text: str) -> bool:
    """A relief/reaction clause needs the adjacent event it refers to."""
    return bool(re.match(r"(?:These|Those|The)\s+(?:attacks?|deals?|transactions?|moves?|measures?|decisions?)\b|(?:这些|上述|该笔|这一)(?:袭击|交易|措施|决定)|(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Today|Yesterday|This|That|It)\b.{0,45}\b(?:relief|respite|reaction|reprieve)\b|(?:周[一二三四五六日]|这|其|昨日|今日).{0,25}(?:缓解|喘息|反应)", text, re.I))


# An explicitly labelled list of other stories is not the title's standfirst.
# Do not split ordinary conjunctions, semicolons or "Also, ..." reporting.
_OTHER_STORIES = re.compile(
    r'(?:^|[.!?。！？;；\n])\s*(?:Plus|Also|Elsewhere|In other news|Also in (?:the )?news|'
    r'Other headlines|More stories|另讯|其他要闻|其他新闻|另见|另外|此外)\s*[:：]', re.I)
_EDITION_LABEL = re.compile(
    r'^(?:The )?(?:Morning|Evening|Afternoon|Daily|Weekly|Weekend|Monthly) '
    r'(?:[\w-]+ ){0,3}(?:Report|Briefing|Digest|Roundup|Bulletin|Newsletter|Wrap)\s*[:：]\s*', re.I)
_SERIES_TAIL = re.compile(
    r'\s+[|｜]\s+(?:(?:20\d\d|Daily|Weekly|Monthly|Annual|Morning|Evening)\s+'
    r'(?:[A-Z][\w-]*,? |and |& ){0,10}(?:Outlook|Briefing|Digest|Newsletter|Roundup|Bulletin)'
    r'|(?:20\d\d年?|每日|每周|年度)\s*[^。！？|｜\d]{1,28}(?:展望|简报|周报|快讯))$')


def editorial_headline_excerpt(text: str) -> str:
    """An exact headline span without delimited format labels or video credits."""
    start = re.match(r"(?:(?:FULL|EXCLUSIVE|LIVE)\s+(?:INTERVIEW|REPORT|COVERAGE)|BREAKING\s+NEWS)\s*[:：]\s*", text, re.I)
    cleaned = text[start.end():] if start else text
    cleaned = _EDITION_LABEL.sub('', cleaned, count=1)
    tail = _SERIES_TAIL.search(cleaned)
    if tail and not re.search(r'\b(?:revenue|profit|earnings|sales|guidance|rating|cuts?|raises?|'
                              r'changes?|revises?|warns?)\b|营收|利润|评级|上调|下调', tail[0], re.I):
        cleaned = cleaned[:tail.start()]
    # Publisher stock-page credits can be truncated at an exchange symbol.
    # Recover the intact statement before that delimited, nominal listing tail.
    from src.processors.news_presentation import _EXCHANGES

    listing = re.search(r'\s+[-–—|]\s+[A-Z][A-Za-z0-9 .&\'’,-]{1,100}\s*\((?:' + _EXCHANGES + r')\s*:\s*[A-Z0-9.-]+\)?(?:\s+[-–—|]\s+[^\n]+)?$', cleaned)
    if listing and not re.search(r'\b(?:raises?|cuts?|expects?|says?|announces?|will|would|could|may|reports?|grows?)\b', cleaned[listing.start():], re.I):
        cleaned = cleaned[:listing.start()]
    # Only a labelled media headline plus an explicit trailing opaque media ID
    # provides enough structure to distinguish credits from factual clauses.
    if start:
        tail = re.search(r"\s+\|\s+[^|\n]{1,100}\((?=[A-Za-z0-9_-]{8,20}\))(?=[^)]*\d)[A-Za-z0-9_-]+\)(?:\s+[-–—]\s+[^|]+)?$", cleaned)
        if tail:
            cleaned = cleaned[:tail.start()]
    return cleaned if cleaned != text else ''


def publication_candidates(item, text: str) -> list[str]:
    """Include adjacent evidence so a financing's investor isn't lost."""
    parts = sentences(text)
    ticker = getattr(item, 'holding_ticker', None)
    result = list(parts)
    headline = editorial_headline_excerpt(text)
    if headline:
        result.insert(0, headline)
    for left, right in zip(parts, parts[1:], strict=False):
        if dependent_excerpt(right) and complete_excerpt(left) and len(left + right) <= 900:
            start = text.find(left)
            end = text.find(right, start + len(left))
            if start >= 0 and end >= 0:
                result.insert(0, text[start:end + len(right)])
                if right in result:
                    result.remove(right)
    if ticker:
        for left, right in zip(parts, parts[1:], strict=False):
            if (holding_in_excerpt(left, ticker) and not holding_in_excerpt(right, ticker)
                    and re.match(r'(?:Instead,? )?(?:It|The (?:company|firm|group|tech giant))\b', right, re.I)
                    and business_fact(right) and len(left + right) <= 900):
                start = text.find(left)
                end = text.find(right, start + len(left))
                if start >= 0 and end >= 0:
                    result.insert(0, text[start:end + len(right)])
            if (not holding_in_excerpt(left, ticker) and holding_in_excerpt(right, ticker)
                    and re.search(r"participat|invest|led by|partner|agreement|supply|customer|参与|投资|领投|合作|供应|客户", right, re.I)
                    and re.search(r"round|financing|deal|transaction|agreement|contract|project|Series|本轮|此次|该|这", right, re.I)
                    and len(left + right) <= 1200):
                # Keep the exact source interval, including its separator.
                start = text.find(left)
                end = text.find(right, start + len(left))
                if start >= 0 and end >= 0:
                    result.insert(0, text[start:end + len(right)])
    return result


def roundup_excerpt(item, ticker: str) -> str:
    summary = getattr(item, 'summary', '') or getattr(item, 'snippet', '') or ''
    return next((part for part in sentences(summary)
                 if company_fact_matches(part, ticker) and complete_excerpt(part)
                 and business_fact(part)), '')


def explicit_old_event(item, text: str, *, max_age_days: int = 2, allow_fresh_update: bool = True) -> bool:
    """Check calendar dates attached to completed events, not comparison baselines.

    Only same-clause event/date bindings are considered. A publication timestamp
    is never substituted for an event date; fiscal periods and 'since' records
    do not date the reporting event. Undated claims remain subject to other gates.
    """
    published = getattr(item, 'published_at', None)
    try:
        published = datetime.fromisoformat(published.replace('Z', '+00:00')) if isinstance(published, str) else published
    except ValueError:
        return False
    if not isinstance(published, datetime):
        return False
    completed = r"\b(?:completed|closed|acquired|announced|launched|released|published|reported|signed|approved|appointed|resigned|opened|began)\b|完成|收购|宣布|发布|公布|签署|批准|任命|辞任|开业|启动"
    calendar = (r"(?P<month>Jan\w*|Feb\w*|Mar\w*|Apr\w*|May|Jun\w*|Jul\w*|Aug\w*|Sep\w*|Oct\w*|Nov\w*|Dec\w*)\.?\s+(?P<day>\d{1,2})(?:,?\s+(?P<year>20\d{2}))?"
                r"|(?:(?P<zyear>20\d{2})\s*年)?\s*(?P<zmonth>\d{1,2})\s*月\s*(?P<zday>\d{1,2})\s*日"
                r"|(?P<iso>20\d{2}-\d{2}-\d{2})")
    old_event = fresh_event = False
    for part in sentences(text):
        for clause in re.split(r"[;；]|\b(?:but|while|whereas)\b|但是|而今天", part, flags=re.I):
            if not re.search(completed, clause, re.I):
                continue
            dated_event = False
            for match in re.finditer(calendar, clause, re.I):
                before, after = clause[:match.start()], clause[match.end():]
                # Historical baselines and financial measurement periods are
                # not the date of the announcement/acquisition/etc.
                if re.search(r"(?:since|from|compared (?:with|to)|as of|ended|ending|截至|自|相比)\s*$", before, re.I):
                    continue
                date_bound = bool(re.search(r"(?:on|in|于|在)\s*$", before, re.I)
                                  or not before.strip()
                                  or re.search(r"(?:released|published|reported)\s*$", before, re.I))
                if not date_bound or re.match(r"\s*(?:以来|之前|以后|之后)", after):
                    continue
                try:
                    if match['iso']:
                        event = date.fromisoformat(match['iso'])
                    else:
                        month = (['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'].index(match['month'][:3].lower()) + 1
                                 if match['month'] else int(match['zmonth']))
                        year = match['year'] or match['zyear']
                        year = int(year) if year else published.year - int(published.month <= 2 and month >= 11)
                        event = date(year, month, int(match['day'] or match['zday']))
                    dated_event = True
                    age = (published.date() - event).days
                    old_event |= age > max_age_days
                    fresh_event |= 0 <= age <= max_age_days
                except ValueError:
                    continue
            if (not dated_event and re.search(r"\btoday\b|\byesterday\b|今日|昨日|今天|昨天", clause, re.I)
                    and not re.search(r"\b(?:recalled|reiterated|reviewed)\b|回顾|重申", clause, re.I)):
                fresh_event = True
    return old_event and not (allow_fresh_update and fresh_event)


def old_event_excerpt(item, text: str) -> bool:
    return explicit_old_event(item, plain_source(text))


def old_event_recap(item) -> bool:
    """Undated continuation clauses must not turn a dated recap into new news."""
    summary = getattr(item, 'summary', '') or getattr(item, 'snippet', '') or ''
    parts = sentences(summary)
    return bool(parts and old_event_excerpt(item, parts[0]) and old_event_excerpt(item, summary))


def undated_immediate_leadership_change(item, text: str) -> bool:
    """A repost timestamp does not date an immediately-effective succession.

    Require an explicit calendar date in the original reporting context; the
    adjacent event sentence must carry it, or a dated wire release must supply
    its dateline. Never accept the collector's fetch/publication timestamp alone.
    """
    if not (re.search(r"effective immediately|即刻生效|立即生效|即时生效", text, re.I)
            and re.search(r"chair(?:man|person)?|\bCEO\b|chief executive|董事长|首席执行官", text, re.I)
            and re.search(r"stepped down|resign|appoint|elect|named|卸任|辞任|任命|当选|出任|接任", text, re.I)):
        return False
    original = plain_source(str(getattr(item, 'summary', '') or getattr(item, 'snippet', '') or ''))
    title = plain_source(str(getattr(item, 'title', '') or ''))
    calendar = (r"(?P<month>Jan\w*|Feb\w*|Mar\w*|Apr\w*|May|Jun\w*|Jul\w*|Aug\w*|Sep\w*|Oct\w*|Nov\w*|Dec\w*)\.?\s+(?P<day>\d{1,2}),?\s+(?P<year>20\d{2})"
                r"|(?P<zyear>20\d{2})\s*年\s*(?P<zmonth>\d{1,2})\s*月\s*(?P<zday>\d{1,2})\s*日")
    parts = [part for part in [title, *sentences(original)]
             if re.search(r"effective immediately|即刻生效|立即生效|即时生效", part, re.I)]
    dateline = _WIRE_DATELINE.search(original[:600])
    if dateline:
        parts.append(dateline[0])
    published = getattr(item, 'published_at', None)
    try:
        published = datetime.fromisoformat(published.replace('Z', '+00:00')) if isinstance(published, str) else published
        if not isinstance(published, datetime):
            return True
        event_dates = []
        for part in parts:
            for match in re.finditer(calendar, part, re.I):
                if match['year']:
                    month = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'].index(match['month'][:3].lower()) + 1
                    event_dates.append(date(int(match['year']), month, int(match['day'])))
                else:
                    event_dates.append(date(int(match['zyear']), int(match['zmonth']), int(match['zday'])))
        # Ambiguous multiple dates need a better source, not a guessed event date.
        return len(set(event_dates)) != 1 or not 0 <= (published.date() - event_dates[0]).days <= 2
    except (ValueError, TypeError):
        return True


# A military strike and a labour strike are different events. Require a
# concrete incident in the headline and an unqualified reference in the lead.
_INCIDENT = re.compile(
    r'\b(?:(?:drone|missile|rocket|air|military|deadly)[ -](?:strike|attack|raid)|'
    r'airstrike|bombing|shelling|(?:attack|raid) (?:on|in|at|near|kills?|hits?))\b'
    r'|无人机袭击|空袭|导弹袭击|爆炸袭击', re.I)
_INCIDENT_REFERENCE = re.compile(
    r'\b(?:(?:for|behind|over|the|this|that)\s+(?:attack|strike|raid|incident)'
    r'|(?:claim(?:s|ed)?|den(?:y|ies|ied)|accept(?:s|ed)?|takes?|took) (?:(?:full|any) )?responsibility)'
    r'\b(?=\s*(?:[.!?;]|$|(?:,\s*)?(?:as|amid|while|but|and|saying)\b))'
    r'|(?:此次|这次|这起|该起)(?:袭击|事件)|(?:声称|宣称|宣布|承认|否认)对此负责', re.I)


def _is_macro_report(item) -> bool:
    # Original collector items and reconstructed audit rows need the same
    # source span when a title contains the only number or incident identity.
    from src.collectors.macro_news import MacroNewsItem

    return isinstance(item, MacroNewsItem) or bool(getattr(item, 'macro_topic', None))


def _needs_incident_title(item, title: str, lead: str) -> bool:
    if not (_INCIDENT.search(title) and _INCIDENT_REFERENCE.search(lead) and not _INCIDENT.search(lead)):
        return False
    return _is_macro_report(item)


def publishable_excerpt(item, text: str) -> bool:
    return _publishable_span(item, text, with_title=False)


def _publishable_span(item, text: str, *, with_title: bool) -> bool:
    title = plain_source(str(getattr(item, 'title', '') or ''))
    if _OTHER_STORIES.search(text):
        return False
    if text == title and (_EDITION_LABEL.match(title) or _SERIES_TAIL.search(title)) and editorial_headline_excerpt(title):
        return False
    # An exact first sentence can still reverse the source's meaning when the
    # next sentence reports that the announced action immediately failed.
    # Keep the complete source span (and a checked translation of it) or omit
    # this item; publishing the first sentence alone states the opposite event.
    summary = plain_source(str(getattr(item, 'summary', '') or ''))
    # A second wire dateline can mask a missing issuer after HTML stripping.
    if (getattr(item, 'holding_ticker', None) and re.search(r'/\s*[,，;；]', text)
            and any(re.match(r'^[,，;；]', reporting_text(part)) for part in sentences(text))):
        return False
    if not with_title and text != title and text in summary and _needs_incident_title(item, title, text):
        return False
    summary_parts = sentences(summary)
    if (len(summary_parts) > 1 and text == summary_parts[0]
            and re.search(r'\b(?:truce|cease[ -]?fire|agreement)\b|停火|协议', text, re.I)
            and re.search(r'\b(?:violat\w*|breach\w*|brok(?:e|en)|collaps\w*|fail\w*)\b|违反|破裂|失效', summary_parts[1], re.I)):
        return False
    for field in ('summary', 'snippet'):
        raw = plain_source(str(getattr(item, field, '') or ''))
        if text != title and digest_navigation(raw) and text in raw:
            return False
        other = _OTHER_STORIES.search(raw)
        if other and text not in title and text in raw[other.start():] and text not in raw[:other.start() + 1]:
            return False
    from src.processors.investment_relevance import ambiguous_money_claim, long_term_noise_reason

    # Interview programme descriptions identify topics, not the interviewee's
    # assertions. A separate says/warns/expects clause remains eligible.
    if (re.search(r"\b(?:discusses|talks about|speaks about)\b|讨论了?|谈论", text, re.I)
            and re.search(r"\b(?:Secretary|Minister|Chair|CEO|Economist|President|Professor)\b|部长|主席|首席|教授", text, re.I)
            and not re.search(r"\b(?:says|said|warns|believes|expects|predicts)\b|表示|认为|警告|预计", text, re.I)):
        return False
    if program_metadata(item, text) or ambiguous_money_claim(text):
        return False
    if getattr(item, 'holding_ticker', None) and long_term_noise_reason(text):
        return False
    if re.search(r"\b(?:should (?:increasingly )?worry|well.positioned)\b|(?:应|应该).{0,6}(?:越来越)?担心|处于有利位置", text, re.I) and not re.search(r"\d", text):
        return False
    if dependent_excerpt(text):
        return False
    return ((not requires_action_context(item) or text == action_context(item))
            and (not getattr(item, 'holding_ticker', None) or holding_in_excerpt(text, item.holding_ticker))
            and context_allows(item, text) and complete_excerpt(text, getattr(item, 'source', ''))
            and not editorial_issue(text) and not promotional_prose(text)
            and not source_boilerplate(text) and not noun_fragment(text) and not navigation_headline(text)
            and not (getattr(item, "holding_ticker", None) and analyst_opinion(text))
            and not old_event_excerpt(item, text) and not undated_immediate_leadership_change(item, text + ' ' + plain_source(str(getattr(item, 'title', ''))) + ' ' + plain_source(str(getattr(item, 'summary', '') or getattr(item, 'snippet', '') or '')))
            and status_has_scope(item, text))


def macro_geography_context(item, *, include_title_quantities: bool = True) -> str:
    """Keep adjacent immutable fields when a standfirst loses the event or its scope.

    This is the exact title/newline/summary source span, never an inferred country
    prefix. Check both fields for completeness and validate the combined span.
    """
    from src.processors.macro_events import extract_event

    title = plain_source(str(getattr(item, 'title', '') or ''))
    summary = plain_source(str(getattr(item, 'summary', '') or ''))
    if not title or not summary or title in summary:
        return ''
    title_event = extract_event(title)
    missing = set(title_event.geography) - set(extract_event(summary).geography)
    # Standfirsts often refer back to the title's instrument, not its country.
    # Preserve the exact adjacent fields rather than inventing an antecedent.
    referential = re.search(r'\b(?:the single currency|this currency|the currency|the metal|the index|the benchmark)\b|这一单一货币|该货币|这一货币|该指数|该金属|这一基准', summary, re.I)
    title_quantities = (include_title_quantities and _is_macro_report(item) and bool(re.search(r'\d', title))
                        and not re.search(r'\d', summary)
                        and not re.match(r'Latest .*News and Analysis|.*: Markets Wrap$', title, re.I))
    incident = _needs_incident_title(item, title, summary)
    context_needed = bool(missing or title_quantities or referential or dependent_excerpt(summary) or incident)
    combined = title + '\n' + summary
    if (context_needed and len(combined) <= 900
            and publishable_excerpt(item, title)
            and (_publishable_span(item, summary, with_title=True) or (dependent_excerpt(summary)
                 and complete_excerpt(summary) and not editorial_issue(summary)
                 and not promotional_prose(summary)))
            and publishable_excerpt(item, combined)):
        return combined
    return ''


def self_contained_headline(title: str) -> str:
    parts = sentences(title)
    if (len(parts) == 2 and re.search(r'\bwith\b|与|和', parts[0], re.I)
            and re.search(r'\b(?:is|was|has been|remains)\s+(?:its|their)\b|是其|是它们的', parts[1], re.I)):
        return parts[0]
    return ''


def factual_excerpt(item) -> str:
    """Prefer a complete operational sentence to an opinion/question headline.

    The immutable title and summary remain attached for context and auditing.
    RSS snippets that merely repeat the headline are not extra evidence.
    """
    if requires_action_context(item):
        return action_context(item)
    if needs_technical_context(str(getattr(item, 'title', ''))) or needs_institution_context(str(getattr(item, 'title', ''))):
        return contextual_excerpt(item)
    if old_event_recap(item):
        return ''
    speaker_excerpt = getattr(item, 'speaker_source_excerpt', '')
    if (speaker_excerpt and speaker_excerpt in plain_source(' '.join(str(getattr(item, key, '') or '')
                         for key in ('snippet', 'summary', 'source_body')))
            and publishable_excerpt(item, speaker_excerpt)):
        return speaker_excerpt
    title = plain_source(getattr(item, 'title', ''))
    summary = plain_source(getattr(item, 'summary', '') or getattr(item, 'snippet', ''))
    headline = editorial_headline_excerpt(title)
    if headline and publishable_excerpt(item, headline):
        return headline
    if (not getattr(item, "holding_ticker", None)
            and re.search(r"\b(?:global leader|leading (?:technology|provider)|first company capable|through your|not your)\b", summary, re.I)
            and publishable_excerpt(item, title) and not re.search(r"\byour\b", title, re.I)):
        return title
    if navigation_headline(title):
        return next((part for part in sentences(summary) if publishable_excerpt(item, part)), '')
    if re.search(r"\bsummary\b|摘要|概要", title, re.I) and not document_types(title):
        typed = next((part for part in sentences(summary) if document_types(part)
                      and publishable_excerpt(item, part)), '')
        if typed:
            return typed
    if _ROUNDUP.search(title):
        return roundup_excerpt(item, getattr(item, 'holding_ticker', '') or '')
    summary = getattr(item, 'summary', '') or getattr(item, 'snippet', '')
    eligible = []
    # Mixed headlines often put a buying pitch before a complete reported fact.
    # Extract only that complete fact, without joining clauses or rewriting it.
    title_parts = sentences(title)
    unambiguous = self_contained_headline(title)
    if unambiguous and publishable_excerpt(item, unambiguous):
        # Do not guess which of two named parties owns an external partner.
        # Keep the self-contained event while retaining both raw source fields.
        return unambiguous
    if promotional_prose(title):
        return next((part for part in title_parts if not promotional_prose(part)
                     and publishable_excerpt(item, part)
                     and (business_fact(part) or re.search(
                         r'go public|IPO|fil(?:e|ed|ing)|上市|招股|提交', part, re.I))), '')
    if len(title_parts) > 1 and _PRICE_EDITORIAL.search(title_parts[0]):
        for part in title_parts[1:]:
            if (complete_excerpt(part) and not _PRICE_EDITORIAL.search(part)
                    and re.search(r'\b(?:bought|purchased|acquired|announced|reported)\b|买入|增持|收购|宣布|营收', part, re.I)):
                return part
    # Macro policy/market reports are not company operating announcements.
    # Keep their exact factual summary (including quantity and time horizon),
    # rather than silently reducing every unfamiliar event to its headline.
    macro_report = _is_macro_report(item)
    context = macro_geography_context(item) if macro_report else ''
    if context:
        return context
    # A vague standfirst must not erase an intact quantitative headline.
    # Price/analyst/editorial titles keep their existing exclusions.
    if (not macro_report and re.search(r'\d', title) and not re.search(r'\d', plain_source(summary))
            and re.search(r'\b(?:owns?|holding|revenue|earnings|dividends?|repurchas\w*|buybacks?)\b|持有|营收|利润|分红|回购', title, re.I)
            and not _PRICE_EDITORIAL.search(title) and not analyst_opinion(title)
            and not re.search(r'Latest .*News and Analysis|How we got here|The (?:real|main) (?:prize|story|takeaway)\b', title, re.I)
            and publishable_excerpt(item, title)):
        return title
    company_report = not macro_report and bool(getattr(item, 'holding_ticker', None))
    measured = []
    for sentence in publication_candidates(item, plain_source(summary)):
        if (publishable_excerpt(item, sentence)
                and len(sentence) >= 30 and not _PRICE_EDITORIAL.search(sentence)
                and not (getattr(item, 'holding_ticker', None) and analyst_opinion(sentence))
                and sentence not in title and title not in sentence):
            if macro_report or business_fact(sentence):
                eligible.append(sentence)
            elif company_report and not business_fact(title) and measured_change(title, sentence):
                measured.append(sentence)
    if not eligible and measured:
        return measured[0]
    usable = (eligible and company_report and publishable_excerpt(item, title)
              and not _PRICE_EDITORIAL.search(title) and not analyst_opinion(title))
    # When a recap contains an explicit fresh update, lead with that update.
    for sentence in eligible:
        if re.search(r'\btoday\b|\byesterday\b|今日|昨日|今天|昨天', sentence, re.I):
            if usable and promotional_announcement(title, sentence):
                return title
            return sentence
    # Prefer the reported financial result over a sentence merely announcing
    # the earnings date; source-company binding is supplied by the collector.
    for sentence in eligible:
        if re.search(r"earnings|revenue|sales|每股|营收|利润", sentence, re.I) and re.search(r"[$%]|美元|%", sentence):
            return sentence
    if eligible and company_report:
        return choose_company_excerpt(title if usable else '', eligible,
                                      names_holding=lambda text: holding_in_excerpt(text, item.holding_ticker))
    if eligible:
        return eligible[0]
    title_sentences = sentences(title)
    if len(title_sentences) >= 2 and navigation_headline(title_sentences[1]):
        return title_sentences[0] if publishable_excerpt(item, title_sentences[0]) else ''
    if len(title_sentences) == 2 and re.match(r"The (?:real|main) (?:prize|story|takeaway)\b|How we got here|What to know|Here.s (?:why|the|what)|What.s next|Here.s where (?:the |this )?stock", title_sentences[1], re.I):
        return title_sentences[0] if publishable_excerpt(item, title_sentences[0]) else ''
    # A rolling news-page title is navigation, not a fact. Prefer its actual
    # complete summary sentence even if it is not a company earnings item.
    if re.match(r'Latest .*News and Analysis|.*: Markets Wrap$', title, re.I):
        return next((s for s in sentences(summary) if publishable_excerpt(item, s) and len(s) >= 30), '')
    if re.search(r'\b(?:Can|Should|Could|Will) .*\?|\b(?:Opportunity|Returns)\?', title, re.I):
        # Do not fill a company slot with a question about investment returns.
        return ''
    return title if publishable_excerpt(item, title) else ''


def company_candidate(item, ticker: str) -> bool:
    title = plain_source(getattr(item, 'title', ''))
    text = title + ' ' + plain_source(getattr(item, 'summary', '') or '')
    from src.processors.investment_relevance import long_term_noise_reason

    # A first-person trade preference or bare forecast is not a company event.
    # Other concrete sentences remain eligible through the usual source selection.
    if re.search(r'\b(?:keeps? me|makes? me|I (?:keep|am|will|would))\s+(?:buying|selling|holding)\b|(?:让我|我会|我仍|我持续).{0,6}(?:买入|卖出|持有)', title, re.I):
        return False
    if long_term_noise_reason(title, plain_source(getattr(item, 'summary', '') or ''),
                              holding_is_subject=company_fact_matches(title, ticker)):
        # A reader-facing teaser can accompany a concrete operating report.
        # Rescue only the independently publishable source passage; the noisy
        # headline itself never becomes the report.
        excerpt = factual_excerpt(item)
        if excerpt == title or not business_fact(excerpt) or long_term_noise_reason(excerpt):
            return False
    if re.search(r"\b(?:net worth|wealth.*shares|richest|biography)\b", title, re.I) and re.search(r"\?|profile|who is|what is", title, re.I):
        return False
    # Appointment beneficiary is the grammatical subject, not the appointee's
    # existing employer. Apply to all configured issuers via collector aliases.
    appointment = re.match(r"(.+?)\s+appoints?\s+.+?\s+to\s+(?:its\s+)?(?:board|board of directors)", title, re.I)
    if appointment and not company_fact_matches(appointment[1], ticker):
        return False
    if _ROUNDUP.search(title):
        return bool(roundup_excerpt(item, ticker))
    excerpt = factual_excerpt(item)
    from src.processors.editorial_evidence import analysis_source
    financial_report = bool(re.search(r'\b(?:reports?|reported)\b.{0,60}\b(?:earnings|revenue|profit|cash flow)\b|(?:报告|公布).{0,20}(?:营收|利润|现金流)', excerpt, re.I))
    scoped_report = bool(re.search(r'\d|\btoday\b|\byesterday\b|今日|昨日', excerpt, re.I))
    if analysis_source(title) and (excerpt == title or not _OPERATING_EVENT.search(excerpt)
                                   or financial_report and not scoped_report):
        # Historical milestones and comparisons packaged for investors are
        # not a new operating report. A separate announcement in the immutable
        # summary or separate reporting sentence can still qualify. A bare
        # historical financial milestone lacks a period or measurement.
        return False
    if analyst_opinion(title) and (analyst_opinion(excerpt) or not (
            _OPERATING_EVENT.search(excerpt) or has_event(excerpt, 'acquisition', 'launch', 'approval', 'completion'))):
        return False
    # An analysis headline is not rescued by another metaphorical fragment.
    # A complete operating announcement in the body remains eligible.
    if editorial_issue(title) == 'valuation_or_editorial_opinion' and not _OPERATING_EVENT.search(excerpt):
        return False
    # A vendor winning a platform's badge is not operating news about that platform.
    # Keep substantive partner contracts, capacity and investments eligible.
    if _PARTNER_PROMOTION.search(title) and not _OPERATING_EVENT.search(title):
        return False
    # A newly published investing commentary can merely recycle last week's
    # launch. Do not turn its undated follow-up clauses into fresh company news.
    if old_event_recap(item):
        return False
    if (ticker == 'MCO' and (_RATING_SERVICE.search(text) or re.search(
            r'(?:upgrad\w*|ratings?|outlook).*\bfrom\s+Moody[’\']?s', title, re.I))
            and not re.search(r'earnings|revenue|profit|营收|盈利|利润|业绩', title, re.I)):
        return False
    return publishable_excerpt(item, factual_excerpt(item)) and (
        not _PRICE_EDITORIAL.search(title) or factual_excerpt(item) != title or bool(_OPERATING_EVENT.search(title)))


def frontier_candidate(item) -> bool:
    title = plain_source(getattr(item, 'title', ''))
    excerpt = factual_excerpt(item)
    return publishable_excerpt(item, excerpt) and (
        not _PRICE_EDITORIAL.search(title) or excerpt != title)


def private_life_story(text: str) -> bool:
    """Narrow gossip filter; ordinary corporate/security reports remain eligible."""
    return bool(re.search(
        r'\b(?:extramarital|extra-marital|marital affair|love affair|romantic affair|'
        r'additional affairs|sexual relationship|private relationship|dating life|divorce proceedings)\b'
        r'|婚外情|婚外恋|私生活|感情生活|私人恋情|离婚诉讼', text, re.I))


def meaningful_quote(item) -> bool:
    text = plain_source(f"{item.title} {item.snippet or ''}")
    if private_life_story(text):
        return False
    # A named investor in a wealth-building pitch does not make the projected
    # returns their recent statement. Preserve actual allocation announcements.
    wealth = re.search(r'\bmake a fortune\b|如何.{0,12}(?:赚|攒到)', text, re.I)
    projection = re.search(r'\b(?:could turn|can turn|may turn|how to get your)\b|变成', text, re.I)
    investment = re.search(r'\b(?:funds?|stocks?|shares?|investors?)\b|指数基金|股票|基金', text, re.I)
    money = re.search(r'\$|\bUSD\b|dollars?|美元|万元', text, re.I)
    if wealth or (projection and investment and money):
        return False
    generic = re.search(r'great to see|very excited|very exciting|AI is the future|很棒|很兴奋|AI 是未来', text, re.I)
    return not generic or bool(re.search(r'\d|capex|capital spending|billion|million|资本开支|产能|投资额', text, re.I))


def neutral_macro_topic(items, *, supported_text: str = '') -> str:
    from src.processors.macro_topics import macro_topic

    text = supported_text or " ".join(plain_source(item.title) for item in items)
    return macro_topic(text)


def macro_candidate(item) -> bool:
    # Symbolic summit colour is not a market/policy development on its own.
    title = plain_source(item.title)
    text = title + ' ' + plain_source(getattr(item, 'summary', '') or '')
    if private_life_story(text):
        return False
    local_colour = re.search(r'\b(?:small .*town|village|locals|neighbou?rhood)\b|小镇|村庄|社区居民', title, re.I)
    crime = re.search(r'terror plot|murder|burglary|alleged plot|恐怖阴谋|谋杀|入室盗窃', text, re.I)
    wider_pattern = (r'sanctions?|trade|oil|shipping|supply|interest rates?|markets? (?:fall|drop|close)'
                            r'|制裁|贸易|石油|航运|供应|利率|市场(?:下跌|关闭)')
    wider_impact = re.search(wider_pattern, text, re.I)
    symbolic_colour = re.search(r"panda diplomacy|熊猫外交", title, re.I)
    personal_colour = re.search(r'\b(?:(?:unusual )?(?:rest|coffee|meal|bathroom|sleep) breaks|private downtime|unusual breaks|health concerns|health speculation|appearance|sleeping|napping)\b|休息安排|健康传闻|健康猜测|打瞌睡', title, re.I)
    # A suspect's biography, individual licence history or weapon description
    # is an incident detail, not a macro development without a wider consequence.
    incident_actor = re.search(r"\b(?:attacker|suspect|assailant|co.pilot|gunman)\b|袭击者|嫌疑人|副驾驶|凶手", title, re.I)
    incident_detail = re.search(r"\b(?:previously|had been|used|background|biography)\b|此前|曾因|背景|使用了?", title, re.I)
    if incident_actor and incident_detail:
        # Digest summaries often advertise unrelated stories after "Plus".
        # Only consequences explicitly attached to this incident can rescue it.
        summary = plain_source(getattr(item, 'summary', '') or '')
        tied = ' '.join(part for part in sentences(summary) if re.search(
            r"(?:after|following|because of|in response to).{0,30}(?:attack|incident|crash)|(?:袭击|事件|事故).{0,12}(?:导致|引发|之后|后)", part, re.I))
        consequence_text = title + ' ' + tied
        impact = re.search(wider_pattern, consequence_text, re.I)
        systemic_consequence = re.search(r"airspace.{0,25}(?:clos|restrict)|(?:clos|restrict).{0,25}airspace|(?:suspend|cancel).{0,25}flights|aviation.{0,25}(?:rules|regulation)|领空.{0,12}(?:关闭|限制)|航班.{0,12}(?:停飞|取消)|航空.{0,12}(?:新规|监管)", consequence_text, re.I)
        if not (impact or systemic_consequence):
            return False
    if personal_colour and not wider_impact:
        return False
    return not ((local_colour and crime or symbolic_colour) and not wider_impact)
