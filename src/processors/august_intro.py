"""八月版卷首语只写经营随想。行情、参考线和策略状态由下方表格呈现。"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

from src.processors.llm_client import LLMClient
from src.processors.presentation_vocabulary import COMPANY_DISPLAY_NAMES

logger = logging.getLogger(__name__)

_TASK_INSTRUCTION = """给晨报读者留一个具体的经营问题。只谈一个可以从实际经营中核实的细节。用平实的现代汉语，开头直接写经营现象。不称呼读者，不虚构读者的经历。
哲学韵味留在问题里。不要文言、金句、比喻、故事、亲历或店铺场景。
只写一两句，二十至四十字，最多一个问号。不写“你会怎么看”之类的追问。不写人名、公司名、数字、新闻、行情或持仓，不预测，不建议交易。"""

# 轮换的是观察角度，不是待拼装的成句。模型无需接触报价、持仓或历史原文。
def _angles(signals):
    kinds = {getattr(s, "signal", None) for s in signals}
    if any(getattr(s, "error", None) for s in signals) or not kinds <= {"NONE", "DCA", "LUMP_SUM"}:
        return ("看不清全貌时，怎样分辨发货少是缺货还是客户不再下单", "退货是产品有问题，还是网页把尺寸写错了",
                "订单签了却没收到钱，客户在等验收还是在拖欠货款", "库存变多，怎样分清提前备货和产品卖不动")
    if "LUMP_SUM" in kinds:
        return ("产品降价后多卖的那部分，有多少只是老客户提前买了", "老客户少下单，是推迟采购还是换了供应商",
                "设备买得便宜，维修和停工的成本怎么比较", "账上现金不少，哪些是已经答应要付给供应商的钱")
    if "DCA" in kinds:
        return ("试用产品的客户，哪些愿意付费续约", "多开一条生产线，靠临时订单还是长期合同养活",
                "利润和收款不同步，哪些钱还留在应收账款里", "客户再下单，是折扣吸引还是产品用得顺手")
    return ("取消优惠后，顾客是否还愿意回来", "产品功能相似时，客户换供应商要付出哪些成本",
            "接一笔大订单，会不会耽误给老客户交货", "客户愿意多付的钱，是为了更快交货还是更少返修")


_REPAIR = {
    "form": "只写一两句完整中文，以句号或问号收尾，不用引号、标题、数字或外文。",
    "unsupported_claim": "删去具体事实、时点和行情判断，只谈一般的经营道理。",
    "trade_call": "只从经营者或顾客的视角落笔，不给投资者操作指示或收益承诺。",
    "generic": "以客户、产品或交易本身作主语，只留一个具体细节，缩到四十字内，不写引导语。",
    "anecdote": "直接提问，删掉虚构的人物、见闻和故事。",
    "register": "改用现代口语，不仿古，不总结格言。",
    "repeat": "换一个开头和经营场景，别复述原句。",
}
_MARKET = re.compile(
    r"今日|今天|昨日|昨天|明日|明天|今晚|本期|本周|上周|近期|近日|当下|当前|目前|今年|去年|本季|本月|昨夜|隔夜|刚刚|最新|"
    r"持仓|标的|个股|美股|港股|大盘|股市|股价|指数|行情|盘中|开盘|收盘|均线|参考线|触发|信号|普涨|普跌|"
    r"新高|新低|涨幅|跌幅|上涨|下跌|跌破|回调|反弹|回落|走强|走弱|暴涨|暴跌|见底|降息|加息|"
    r"央行|美联储|宣布|披露|获批|据悉|据报道|同比|环比|"
    r"[零〇一二两三四五六七八九十百千万亿]+(?:只|成|倍|元|个百分点|周|季度)|百分之|翻了?一番|"
    r"(?:几家|多家|全部|所有|其余|多数|少数)(?:的)?(?:企业|公司|股票)|"
    r"市场.{0,4}(?:一片|普遍|高位|低位|平静|震荡)|价格.{0,6}(?:红线|站上|高位|低位|高于|低于|涨|跌)|"
    r"(?:营收|收入|利润|盈利|需求|销量|订单|价格|估值|成本|现金流).{0,6}"
    r"(?:已经|已|将|正在|都在|连续|大幅|持续)(?:增长|增加|下降|下滑|回升|翻倍|创|超)"
)
_TRADING = re.compile(
    r"买入|卖出|买进|卖掉|增持|减持|调仓|加仓|减仓|建仓|清仓|补仓|满仓|仓位|定投|抄底|"
    r"止损|止盈|逢低|追高|做多|做空|入场|离场|买点|卖点|重仓|赶紧|果断出手|加码|投进去|押注|"
    r"(?:正是|正好|适宜|趁早).{0,6}(?:布局|进场|出手|买|卖)|"
    r"(?:建议|应该|应当|立即|不妨|可以|适合|值得|务必|趁机).{0,6}(?:买|卖|布局|出手)|"
    r"稳赚|必赚|保本|必有回报|保证收益|毫无风险|(?:一定|必然).{0,4}(?:回报|获利|翻番|翻倍)"
)
_DETAIL = re.compile(
    r"企业|公司|经营|生意|商家|商铺|店铺|店主|门店|开店|小店|顾客|客户|回头客|用户|产品|"
    r"服务|质量|品质|退货|交货|订单|价格|成本|利润|现金|收款|账|股东|资本|管理|设备|库存|员工|供应商|"
    r"合同|续约|续费|验收|采购|发货|货款|返修|维修|产线|生产线|销量|折扣|缺货"
)
_ANECDOTE = re.compile(
    r"我|亲眼|亲历|听说|听闻|记得|从前|某家|某位|某号|有位|有个|曾有|有一[家位次天]|"
    r"(?:顾客|客户|老板|朋友|店主|掌柜|经理|有人|有客)(?:曾经?|曾向我|笑着|跟我)?(?:说|问起|问道|告诉|谈起|提起)|"
    r"(?:走进|路过|经过).{0,5}(?:店|铺|柜台)"
)
_REGISTER = re.compile(
    r"余谓|吾|矣|哉|岂|乃|非独|非止|方是|方能|之道|之理|之故|者，|亦在|盖其|"
    r"古人|俗话|常言|有道是|静水流深|细水长流|行稳致远|不忘初心|守得云开|"
    r"时间的朋友|时间会给|岁月|风雨|风浪|真正的.{0,6}(?:不在|不是|在于)"
)
_SHOP = re.compile(r"老店|小店|柜台|柜上|掌柜|店铺|店主|铺子|街角|街边|店里")


def _edition_day(history) -> date | None:
    day = getattr(history, "today", None)
    if isinstance(day, datetime):
        return day.date()
    return day if isinstance(day, date) else None


def _repeated(text: str, history) -> bool:
    today = _edition_day(history)
    rows = getattr(history, "rows", None)
    if not today or not isinstance(rows, (list, tuple)):
        return False
    cutoff = (today - timedelta(days=14)).isoformat()
    recent = (today - timedelta(days=2)).isoformat()
    current = re.sub(r"[^一-鿿]", "", text)
    for row in rows:
        if (not isinstance(row, dict) or row.get("section") != "holdings_intro"
                or not cutoff <= str(row.get("date", "")) <= today.isoformat()
                or not isinstance(row.get("text"), str)):
            continue
        old = re.sub(r"[^一-鿿]", "", row["text"])
        # Distinct topics can still read like the same questionnaire.
        if str(row["date"]) >= recent and (old.startswith(current[:4]) or any(
            re.search(form, text) and re.search(form, row["text"])
            for form in (r"是.{2,25}还是.{2,25}？$", r"有多少.{2,35}？$", r"^如果.{2,30}，")
        )):
            return True
        match = SequenceMatcher(None, current, old, autojunk=False)
        if (_SHOP.search(current) and _SHOP.search(old)
                or old.startswith(current[:7]) or match.ratio() >= 0.72 or match.find_longest_match().size >= 14):
            return True
    return False


def intro_errors(text: str, *, history=None) -> list[str]:
    """按刊发当日的历史复核完整卷首语，不改写正文，不写入历史。"""
    if (not isinstance(text, str) or not 14 <= len(text) <= 110
            or not re.fullmatch(r"(?:[一-鿿][一-鿿，、；：]{3,}[一-鿿][。？]){1,2}", text)
            or re.search(r"[，、；：]{2}|(?:但是|然而|因为|所以|尽管|如果|而且|以及|却|而|与|的)[。？]", text)):
        return ["form"]
    errors = []
    if _MARKET.search(text) or any(name in text for name in COMPANY_DISPLAY_NAMES.values()):
        errors.append("unsupported_claim")
    if _TRADING.search(text):
        errors.append("trade_call")
    if _ANECDOTE.search(text):
        errors.append("anecdote")
    if _REGISTER.search(text):
        errors.append("register")
    if (len(text) > 60 or text.count("？") > 1 or re.search(r"你|您|核实的是|关注的是|值得注意|(?:哪个|什么|哪些)细节.{0,8}(?:区分|分清|分辨)", text)
            or not _DETAIL.search(text) or re.search(r"让我们|值得关注|众所周知|正如|卷首语|开场白|建议如下", text)):
        errors.append("generic")
    if text.endswith("。") and re.search(r"究竟|到底|吗。$|呢。$", text):
        errors.append("form")
    clauses = [part for part in re.split(r"[，。？；：]", text) if len(part) >= 5]
    if len(clauses) != len(set(clauses)) or _repeated(text, history):
        errors.append("repeat")
    return errors


def fallback_question(signals, generated_at) -> str:
    """Use the same business question when unavailable, without a fabricated market view."""
    angles = _angles(signals)
    return angles[generated_at.date().toordinal() % len(angles)] + "？"


def write_intro(signals: list[Any], *, client: LLMClient, history=None) -> str | None:
    """至多两次。未通过时交给现有模板兜底，不截断或拼接未通过的文本。"""
    if not signals or client is None:
        return None
    day = _edition_day(history)
    index = day.toordinal() if day else 0
    angles = _angles(signals)
    forms = (
        "问一个有明确对象的问题，问完即止。",
        "用陈述句写一种常见情况和一个判断依据。",
        "写出两种可能的解释，留一个可以验证的问题。",
    )
    repair = ""
    for attempt in range(2):
        prompt = "经营问题的切口：" + angles[index % len(angles)] + "。" + forms[index % len(forms)] + repair
        try:
            response = client.chat(prompt, task_extra=_TASK_INSTRUCTION, task_only=True, max_tokens=240,
                                   temperature=0.65, timeout=20, thinking=False)
        except Exception as exc:
            logger.warning("august_intro.unavailable type=%s", type(exc).__name__)
            continue
        text = response.text.strip() if isinstance(getattr(response, "text", None), str) else ""
        errors = intro_errors(text, history=history)
        if not errors:
            return text
        logger.info("august_intro.rejected attempt=%d reasons=%s", attempt + 1, errors)
        repair = "\n请重写。" + "".join(_REPAIR[reason] for reason in errors)
        if "repeat" in errors or "generic" in errors:
            index += 1
    return None
