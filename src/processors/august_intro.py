"""
持仓引言改写(M5 加工)。

把固定的、教科书式的持仓数量说明段落,
改写为简短、有哲学意味、文笔讲究的开场白(60-110 字,prompt 内硬约束)。

设计要点:
- 输入是当日全部 StockSignal，按各自策略列出参考线、用途及偏离度
- 输出是单段中文,直接渲染到模板
- 行文基调:Berkshire 致股东信 / Howard Marks Memo / 巴菲特价值投资框架
- 失败时返回 None,模板降级到原文案
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from typing import Any

from src.collectors.stocks import StockSignal
from src.processors.llm_client import LLMClient
from src.utils.signal_history import verified

logger = logging.getLogger(__name__)

_MAX_ATTEMPTS = 2


_TASK_INSTRUCTION = """\
任务:基于今日持仓的实际信号与偏离度,写**一段富有哲学韵味、文采斐然、发人深省**的中文开场白
(60-110 字,1-2 句),作为晨报「持仓信号」章节的首句。

【风格基调(必读)】
- 取法 Berkshire 致股东信 / Howard Marks《Memo to Oaktree Clients》/
  芒格《穷查理宝典》—— 那种节制、洗练、有古典文气、读完让人回味的语调
- 可以化用古典意象、诗句意境、东西方哲学命题(如"潮水退去""时间的复利""逆水行舟"
  "祸福相倚""大智若愚""曲突徙薪"等),但**不要直接引用名句**
- 必须**与今日具体持仓信号有自然关联**——例如全是 NONE 的安静日子可写"喧嚣之外"的克制;
  出现 DCA/Lump-sum 时可写"风起于青萍之末"或"折扣即馈赠"的耐心;价格普遍高于均线时
  可写"潮高时不忘退潮"的清醒
- 文采要"雅而不晦",一句话能让读者停下来思考一秒,而不是空泛的鸡汤

【硬约束】
- 只输出**那段开场白本身**的中文文字,不带前言、不带解释、不带 markdown、不带引号、不分点
- 字数 60-110 字之间,1-2 句最佳;**绝不超过 110 字**
- **不要 AI 腔**:不写"今日""让我们""在当前市场环境下""值得我们关注"
- **不要重复**持仓总数、美股/港股数量这类结构性陈述(模板会动态生成)
- **不要劝告**读者具体怎么操作("应该买入""建议加仓"全禁)
- **不要堆砌**"耐心""纪律""安全边际"这些词;要让读者**感受到**这些品质而非看到这些字
- 必须暗合今日实际:全 NONE / 多个 DCA / 多个 LUMP_SUM / 价格普遍高位 vs 普遍低位
"""


def _signal_detail(s: StockSignal) -> str | None:
    """与持仓表使用同一组参考线。只要买入线有效，观察线缺失不影响信号。"""
    if not verified(s):
        return None
    try:
        roles = ("定投 DCA" if s.strategy.dca_line else "仅观察，不触发", "大额 LUMP_SUM")
        refs = []
        for line, role in zip(s.reference_lines, roles, strict=True):
            value, delta = line["value"], line["delta"]
            valid = (value is not None and math.isfinite(value) and value > 0
                     and delta is not None and math.isfinite(delta * 100))
            deviation = f"{delta * 100:+.1f}%" if valid else "—"
            refs.append(f"{line['label']}（{role}）:{deviation}")
        return f"{s.last_close:.2f} | {' / '.join(refs)} | {s.signal}"
    except (AttributeError, ArithmeticError, TypeError, ValueError):
        return None


def _format_input(signals: list[StockSignal]) -> str:
    """取数失败不计入无信号，不向模型传递异常详情。"""
    counts = Counter()
    rows = []
    for s in signals:
        detail = _signal_detail(s)
        counts[s.signal if detail else "error"] += 1
        rows.append(f"- {s.holding.ticker} | {detail or '取数失败'}")
    summary = (f"信号汇总:LUMP_SUM={counts['LUMP_SUM']},DCA={counts['DCA']},"
               f"无信号={counts['NONE']},取数失败={counts['error']}")
    return "\n".join([summary, "", "逐只明细(ticker | 现价 | 参考线、用途与偏离度 | 信号):", *rows])


def incomplete_intro(signals: list[StockSignal]) -> str | None:
    """缺数时不请模型猜测未核实的股票。已核实的信号仍然保留。"""
    valid = [s for s in signals if verified(s)]
    if len(valid) == len(signals):
        return None
    if not valid:
        return "本期持仓行情暂缺，暂不判断信号。"
    active = [f"{s.holding.ticker} {'大额' if s.signal == 'LUMP_SUM' else '定投'}"
              for s in valid if s.signal != "NONE"]
    absent = [s.holding.ticker for s in signals if not verified(s)]
    missing = "、".join(absent) if len(absent) <= 3 else f"另有 {len(absent)} 项"
    fact = "中，当前信号为" + "、".join(active) if active else "均未触发信号"
    return f"已核实的 {len(valid)} 项持仓{fact}。{missing} 行情暂缺，暂不判断。"


def write_intro(signals: list[Any], *, client: LLMClient, history=None) -> str | None:
    """按当日信号写一段卷首语，生成失败时由模板使用备用引言。"""
    if not signals:
        return None
    payload = _format_input(signals)
    text = ""
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = client.chat(
                payload,
                task_extra=_TASK_INSTRUCTION,
                max_tokens=800,
                temperature=0.7,
                timeout=20,
                thinking=False,
            )
        except Exception as exc:
            logger.warning("august_intro.unavailable type=%s", type(exc).__name__)
            continue
        raw = getattr(resp, "text", None)
        text = raw.strip() if isinstance(raw, str) else ""
        if text:
            break
        logger.warning("holdings_intro.empty attempt=%d/%d", attempt, _MAX_ATTEMPTS)
    if not text:
        return None
    # 去除偶发的引号包裹与 markdown
    text = text.strip("\"'“”「」 ").strip()
    if text.startswith("```"):
        text = text.strip("` \n")
    # 极端长度兜底:模型可能溢出,截到约 200 字
    if len(text) > 200:
        text = text[:200].rstrip("。!?,;:") + "。"
    logger.info("holdings_intro.ok chars=%d", len(text))
    return text
