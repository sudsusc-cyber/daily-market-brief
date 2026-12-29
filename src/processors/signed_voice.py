"""Format a verified statement with the speaker credited only in the byline.

Keep the translation intact for verification. Parse the reporting clause at
sentence boundaries, never replace a name everywhere it occurs.
"""

from __future__ import annotations

import re

from src.processors.speaker_attribution import _aliases

# Additional attested spellings in translated bylines only. Never use these
# display forms to establish a speaker's identity in the original article.
_DISPLAY = {
    "Dario Amodei": ("达里奥·阿莫代伊", "达里奥·阿莫迪"),
    "Satya Nadella": ("萨蒂亚·纳德拉",),
    "Sam Altman": ("萨姆·奥尔特曼", "萨姆·奥特曼"),
}

_ROLE = (r"(?:首席(?:执行|财务|技术|运营|投资|经济)官|首席经济学家|执行董事|董事长|"
         r"联合创始人|创始人|联席总裁|总裁|董事总经理|负责人|主席|行长|发言人|CEO|CFO|COO|CTO)")
_AFFILIATION = r"(?:[^，。；：！？,“”]{0,42}?(?:" + _ROLE + r"|的|[’']s)\s*)?"
_BRIDGE = (r"(?:\s*[（(][^()（）]{1,38}[)）])?\s*"
           r"(?:(?:日前|当日|当天|此前|近期|近日|今天|昨天|今日|昨日|曾经|曾|周[一二三四五六日]|公开|明确|还|也|再次|进一步)\s*)*"
           r"(?:(?:在|接受)[^，。；：！？]{0,30}?(?:时|采访中|声明中|信中|会上|期间|周[一二三四五六日])[，,]?\s*)?"
           r"(?:(?:对|向)[^，。；：！？]{1,24}?)?")
# Longer expressions come before their prefixes. In particular 称赞 and 说服
# are real predicates and must never be cut in half.
_SAY = (r"(?:告诉(?:记者|媒体|国会|议员|股东|投资者|分析师|员工|董事会|客户|监管机构)|"
        r"告诉[^，,。；！？：:]{1,32}(?=[，,：:])|"
        r"(?:给出回应|发出警告|提出警告|表示担忧称|谈及此事时表示|警告|提醒|回应|坦言|强调|分析|解释|指出|提到|承认|补充|宣布|重申|表示|认为|"
        r"直言不讳地说|直言|声称|宣称|谈及|谈到|提及|披露|透露|表态|总结|撰文指出|判断|评论)(?:说|称|道)?|"
        r"写道|说道|说到|称(?!赞|为|作|号|之)|说(?!服|明|法)|"
        r"(?<![A-Za-z])(?:said|says?|warned|warns?|believes?|wrote|noted)\b)")
_ACTION = r"(?:呼吁|建议|预计|预期|预测|否认|承诺|主张|提议|敦促|支持|反对|决定|计划|拒绝|要求)"
_VERB = "(?:" + _SAY + "|" + _ACTION + ")"
_CONTEXT = (r"(?:(?:在[^，。！？；]{0,36}?(?:采访中|会上|演讲中|声明中|信中|采访时|时)|"
            r"据[^，。！？；]{0,36}?(?:报道|消息))[，,]\s*)?")
_ANAPHOR = r"(?:我(?!们|" + _ACTION + r")|他|她|其(?=表示|称|指出|说)|本人|这位" + _ROLE + r"|该" + _ROLE + ")"
_LEAD = r"(?:^|(?<=[。！？；]))\s*"
_SEPARATOR = r"\s*[，,：:]?\s*"
_END = r"[。！？.!?]?"
_PUBLISHER_QUOTE = re.compile(r'^“([^“”]+)”([。！？]?)$')


def _speaker(person: str, person_en: str, binding: dict) -> str:
    names = set(_aliases(person, person_en))
    if binding.get("kind") == "resolved_surname" and binding.get("full_name") in names:
        names.add(binding["full_name"].rsplit(" ", 1)[-1])
    for full in names.intersection(_DISPLAY):
        names.update(_DISPLAY[full])
    names = sorted(filter(None, names), key=len, reverse=True)
    return r"(?:" + "|".join(map(re.escape, names)) + r")(?![A-Za-z])"


# Move the modal past an explicit addressee only at the start of a request.
# Never search for an institution inside an object such as “加强政府监管”.
_RECIPIENT = (
    r"(?:各国|各地|各级|各|联邦|中央|地方|当地|相关|有关|金融|行业|网络安全|技术|科技|监管|所有){0,2}"
    r"(?:政府|部门|机构|专家|企业|公司|银行|平台|投资者|开发者|监管者|监管方|决策者|立法者|国会|公众|各方|大家|我们)"
)
_DIRECTIVE = r"应|必须|需要|要|不要|不得|切勿|尽快|立即|提供|给予|帮助|支持|加|推|采取|协助|介入|参与|公布|公开|制定|出台|停止|降低|以|在|为|对|向"
_ADDRESSEE = re.compile(_RECIPIENT + rf"(?={_DIRECTIVE})")
_ADDRESSEE_V31 = re.compile(_RECIPIENT + rf"(?=给出|作出|明确|发布|实施|建立|{_DIRECTIVE})")


def _request(body: str, version: int) -> str:
    addressee = (_ADDRESSEE_V31 if version >= 31 else _ADDRESSEE).match(body)
    split = addressee.end() if addressee else 0
    if body[split:].startswith(("应", "必须", "需要", "要", "请", "不要", "不得", "切勿")):
        return body
    if re.match(r"^(?:随着|如果|当|在|为)[^。；，]{1,40}，(?:应|需|必须)", body):
        return body
    return body[:split] + "应" + body[split:]


def _content(act: str, body: str, source: str, version: int) -> str:
    # Keep the distinction between forecast, denial, commitment and fact.
    if act in ("呼吁", "敦促"):
        if version >= 30:
            body = _request(body, version)
        elif not body.startswith(("应", "必须", "需要", "要", "尽快", "请")):
            body = "应" + body
    elif re.fullmatch(_ACTION, act):
        body = act + body

    if re.search(r"\b(?:said|says?|noted|explained|wrote)\s+(?:that\s+)?(?:she|he)\b", source, re.I):
        body = re.sub(r"^(?:自己|他|她)(?=已|并未|从未|尚未|没有|否认|将|计划|打算|仍|正|曾|[“\"])", "我", body)
    body = re.sub(r"^自己(?=[“\"])", "", body)
    # A clause such as 'he added' carries no new content. Leave the actual
    # commitment, forecast or request outside the original, partial quotation.
    body = re.sub(r"([，。；])(?:他|她)?(?:并|又|还)?(?:补充道|补充说|强调称|表示(?!了)|指出|称(?!赞|为|作|号|之))[，：]?(?=[^。！？])", r"\1", body)
    if version >= 30:
        body = re.sub(
            r"([，。；])(?:他|她)?(?:并|又|还)?(?:呼吁|敦促)[，：]?([^，。；！？]+)",
            lambda match: match[1] + _request(match[2], version), body,
        )
    else:
        body = re.sub(r"([，。；])(?:他|她)?(?:并|又|还)?(?:呼吁|敦促)[，：]?(?!应|需|必须)", r"\1应", body)
    body = re.sub(r"([，。；])(?:他|她)(?=承诺|决定|计划|否认)", r"\1", body)
    return body.strip()


def _topic_statement(text: str, front: str, source: str, version: int) -> str:
    """Keep the subject of an answer, including amounts, without inventing a causal link."""
    # Parse the whole frame first. Otherwise the generic bridge swallows the
    # topic in 在谈及…时, or the short verb 谈及 leaves a dangling 时说.
    topic = (r"(?:当|在)?(?:谈到|谈及|提到|提及|说起|谈论|讨论|被问及|被问到|回应)"
             r"(?P<topic>[^，,。！？；：:]{1,90}?)时" + _SEPARATOR)
    tail = r"(?P<act>回答(?:说|道)?|答道|" + _VERB + r")" + _SEPARATOR + r"(?P<body>[^。！？；]+)"

    def replace(match):
        subject = match['topic'].strip()
        body = match['body'].strip()
        if not subject or not body or body.startswith(('了', '过，', '的，')):
            return match[0]
        statement = _content(match['act'], body, source, version)
        if subject in ('此事', '这一点', '这一问题', '该问题') or statement.startswith(subject):
            return statement
        return '关于' + subject + '，' + statement

    for frame in (front + topic, topic + '(?:' + front + ')?'):
        text = re.sub(_LEAD + frame + tail, replace, text, flags=re.I)
    return text


# 这些短语是编辑预告，不是发言内容。只删句末的空预告，后面有具体内容时保留。
_TEASER = re.compile(
    r"(?:[，,。！!：:、]|[—–-]{1,2})\s*(?:(?:并|还|也|并且|他|她|随后|同时|以下|这里|这就是)\s*){0,3}"
    r"(?:(?:介绍|分享|透露|解释|展示|说明|讲述|披露|揭示|阐述|详述|列出)了?|是|就是)?"
    r"(?:自己|他|她|其)?的?(?:具体|详细|背后|其中|相关)?的?"
    r"(?:做法|方法|步骤|详情|原因|细节|缘由|如何做到的|怎么做的|如何操作的|过程|方式)"
    r"(?:如下)?[。！？.!?：:]*$"
)
_SOURCE_TEASER = re.compile(
    r"(?:here(?:['’]s| is| are) (?:how|why|what|the (?:reason|details))|"
    r"(?:explains?|reveals?|shares?) (?:how|why)|read (?:on|more)|以下是|具体做法|原因如下)",
    re.I,
)


def _signed_prose(body: str, source: str, name: str) -> str:
    if _SOURCE_TEASER.search(source):
        core = _TEASER.sub("", body).strip()
        if core and core != body:
            body = core.rstrip("。") + "。"
    # 只有原文把动作直接接在署名者的自述之后，才省去回指。宾语、所有格、
    # 另一人的动作、引用他人的原话均不能自动改成署名者的自述。
    own_action = name + (
        r"\s*(?:(?:says?|said|explains?|reveals?|notes?|added|writes?|wrote)"
        r"\s+(?:that\s+)?(?:he|she)\b|(?:tells?|told)\s+[^,.!?]{1,45}\s+(?:he|she)\b|(?:称|表示|说)[，,：:]?\s*(?:自己|他|她))"
    )
    if re.search(name + r"\s+(?:says?|said|writes?|wrote)\s+(?:that\s+)?(?:his|her)\b", source, re.I):
        body = re.sub(r"^自己(?=被迫|曾被|已被|离职|辞职|卸任)", "", body)
    if re.search(own_action, source, re.I):
        body = re.sub(
            r"^(?:他|她|自己|该人士|这位人士)(?=(?:正在|已经|曾经|将|会|也|还|经常|常常|仍|已|正|曾|一直|从未|不|没有)*"
            r"(?:使用|用|利用|采用|通过|借助|在|依靠|依赖|选择|参与|负责|坚持|决定|把|将|愿意|拒绝|支持|反对|被迫|让|离开|卸任|辞职))",
            "", body,
        )
    return body


def signed_text(text: str, person: str, *, person_en: str = "", binding: dict | None = None,
                _version: int = 31) -> str:
    """Remove the signed speaker's frame. Never infer a different person's identity."""
    if not text or not person:
        return text
    binding = binding or {}
    if binding and binding.get("person") != person:
        return text
    source = binding.get("excerpt") or ""
    name = _speaker(person, person_en or binding.get("person_en", ""), binding)
    speaker = _AFFILIATION + name
    if source and not re.search(name, source, re.I):
        return text
    # Names are stripped only as the speaker, never as the object of a claim.
    anaphor = _ANAPHOR
    if _version >= 31 and re.search(name + r"\s*(?:says?\b|said\b|writes?\b|wrote\b|表示|说|称)", source, re.I):
        anaphor += r"|该人士|这位人士"
    credit = r"(?:" + speaker + "|" + anaphor + r")" + _BRIDGE
    front = _CONTEXT + credit
    # Also accept a role-only restatement in the translation. This is not
    # used as evidence of identity, which is checked on the source separately.
    title = _CONTEXT + r"(?:该公司|该行|这家公司的?)?" + _ROLE + _BRIDGE
    front = "(?:" + front + "|" + title + ")"
    if _version >= 30 and "问道" in text:
        # A question needs its own attribution. A source may ask a different
        # person's question and only then report the signed speaker's answer.
        direct = name + r"\s*(?:asks?\b|asked\b|问道)"
        lead = (r"^\s*['‘“\"][^?？]{1,260}[?？]['’”\"]\s*"
                r"(?:(?:[\w.\-]+\s+){1,4}(?:CEO|CFO|chief executive)\s+)?"
                + name + r"\s+(?:calls? for|urges?|warns?)\b")
        if not source or re.search(direct + "|" + lead, source, re.I):
            text = re.sub(
                _LEAD + _CONTEXT + speaker + r"\s*问道\s*[，,：:]\s*"
                r"(?P<question>[^。！？?；]{1,180})[？?。]",
                lambda m: m["question"] + "？", text, flags=re.I,
            )
    if _version >= 29:
        text = _topic_statement(text, front, source, _version)
    who = r"(?:" + speaker + r"|[我他她其]|本人)"
    view = re.compile(_LEAD + _CONTEXT + r"(?:(?:在" + who + r"(?:看来|眼中)|据" + who
                      + r"(?:介绍|透露|所述)|依" + who + r"之见)[，,：:]\s*|"
                      + who + r"的(?:观点|看法|判断)是" + _SEPARATOR + ")", re.I)
    frame = re.compile(_LEAD + front + "(?P<act>" + _VERB + ")(?P<sep>" + _SEPARATOR + ")"
                       + r"(?P<body>[^。！？；]+)", re.I)
    text = re.sub(r"[，,]\s*" + speaker + _BRIDGE + _SAY + r"(?=[。！？.]?$)", "", text, flags=re.I)
    text = view.sub("", text)
    text = re.sub(_LEAD + _CONTEXT + speaker + r"\s*[：:]\s*(?=\S)", "", text, flags=re.I)
    # Older display records occasionally start with the reporting verb alone.
    text = re.sub(_LEAD + r"(?:向[^，。；：！？]{1,16})?" + _SAY + r"[，,：:]\s*", "", text, flags=re.I)
    # A short opening quotation and a call for action are separate statements.
    call = re.fullmatch(r"(?P<quote>“[^“”]+”)[:：]\s*" + speaker + r"(?:呼吁|敦促)(?P<ask>[^。！？]+)" + _END, text, re.I)
    if call:
        return call["quote"] + "。" + _content("呼吁", call["ask"], source, _version) + "。"

    def strip(match):
        body = match["body"].strip()
        if not body or (not match["sep"].strip() and body.startswith(("了", "着", "的", "过", "，", "：", "；"))):
            return match[0]
        return _content(match["act"], body, source, _version)

    # Permit two consecutive layers such as “he added that, in his view”.
    for _ in range(2):
        before = text
        text = view.sub("", frame.sub(strip, text))
        if text == before:
            break
    text = re.sub(_LEAD + r"(?:(?:他|她|本人)(?=承诺|计划|决定|否认))", "", text)
    # Clauses joined by a conjunction may put the speaker in the middle.
    text = re.sub(r"([，,](?:但|而|不过|同时|随后|对此|并)?\s*)" + credit + _SAY + _SEPARATOR, r"\1", text, flags=re.I)
    # A short fragment may be in quotation marks. Do not enclose the entire
    # translated paraphrase in quotation marks unless the source was quoted.
    quote = _PUBLISHER_QUOTE.fullmatch(text)
    if quote and source and not re.search(r'[“‘"]|(?<!\w)\x27', source):
        text = quote[1] + quote[2]
    if _version >= 31:
        text = _signed_prose(text.strip(), source, name)
    return text.strip()


def unresolved_credit(body: str, person: str, *, person_en: str = "") -> bool:
    """Never publish an unresolved third-party attribution under this byline."""
    if re.search(r"问道\s*[，,：:]", body):
        return True
    if not body.strip() or re.search(r"时\s*[，,]?\s*" + _SAY + r"\s*[，,：:]", body):
        return True
    name = _speaker(person, person_en, {})
    # Unknown third parties cannot simply lose their names and become the
    # signed speaker. Reject the item when it still opens as a report.
    other = r"(?:[一-鿿·]{2,6}|[A-Z][a-z]+(?: [A-Z][a-z]+){1,2})"
    # A residual appeal with a different subject is not a request from
    # the byline. Do not reject the noun in “回应公众的呼吁”.
    if re.search(r"(?:^|[，,。！？；])\s*" + _AFFILIATION + r"(?:" + other + r"|" + _ROLE
                 + r")" + _BRIDGE + r"(?:呼吁|敦促)(?=[^书信，,。！？；])", body):
        return True
    suspect = (r"(?:^|[。！？；])\s*(?:" + _CONTEXT + r"(?:" + _AFFILIATION
               + r"(?:" + name + r"|" + other + r")|" + _ANAPHOR + r")" + _BRIDGE + r")?"
               + r"(?:表示|告诉|警告|指出|写道|强调|透露|认为|声称|称[，：]|说[，：])(?!了|的|过|服|明|赞)")
    # Do not take a different institution's unnamed executive or another
    # speaker's embedded opinion as the byline's own words.
    indirect = (_LEAD + _CONTEXT + r"(?:(?:在|据|依)" + other + r"(?:看来|眼中|介绍|透露|所述|之见)[，,：:]|"
                + r"(?:[^，。！？；]{1,30}" + _ROLE + "|" + other + ")" + _BRIDGE + _SAY + r"[，,：:])")
    body = re.sub(_LEAD + r"(?:我)?否认(?:自己)?(?:曾经?)?(?:表示|说|写道|提到)", "否认", body)
    if re.search(indirect, body):
        return True
    return bool(re.search(suspect, body) or re.search(
        r"(?:^|[。！？；])(?:据|在)?" + _AFFILIATION + name
        + r"[^，。！？；]{0,30}?(?:表示|指出|看来|提到|说[：，]|称[：，]|称$|[，,：:])", body, re.I
    ))
