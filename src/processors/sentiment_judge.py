"""
情绪综合判断(模块 5 加工)。

verdict(温度档位)由**确定性加权打分**得出,同样输入永远同样档位:
  - 4 指标各打 0-100 分(0=极度恐慌,100=极度贪婪)
  - 核心-辅助加权(CNN + VIX 决定主方向,其余指标只小幅校正)
  - 失败指标从权重中剔除并重新归一化;无核心指标时不生成结论
  - 阈值切档:<25 极度恐慌 / 25-40 偏冷 / 40-60 中性 / 60-75 偏热 / >75 极度贪婪

同日两项主指标直接解释各自的映射方向。其余情形下，模型仅解释已经固定的结论。

输入:SentimentBundle(4 个指标的 当前 / 上期 / rating / unit)
输出:dict { verdict, argument, score, breakdown } 或 None
"""

from __future__ import annotations

import json
import logging
import math
import re

from src.collectors.sentiment import SentimentBundle
from src.processors.llm_client import LLMClient

logger = logging.getLogger(__name__)

_MAX_ARGUMENT_ATTEMPTS = 2
_ARGUMENT_FALLBACK = "指标仍按确定性规则计算，文字说明本期从略。"


# ──────────────────  确定性打分  ──────────────────

_WEIGHTS: dict[str, float] = {
    # 核心层85%:直接反映美股市场情绪与 30 天隐含波动率。
    "CNN Fear & Greed": 0.45 / 0.98,
    "VIX": 0.40 / 0.98,
    # 辅助层15%:用于交叉验证,不得单独决定当日情绪。
    "高收益债利差": 0.08 / 0.98,
    "DXY": 0.05 / 0.98,
}

_PRIMARY_METRICS = frozenset({"CNN Fear & Greed", "VIX"})
_MIN_EFFECTIVE_WEIGHT = 0.50
_MIN_VALID_METRICS = 2


def _piecewise_linear(x: float, points: list[tuple[float, float]]) -> float:
    """分段线性插值:points 必须按 x 升序。x 超出端点时夹到端点 y。"""
    if x <= points[0][0]:
        return points[0][1]
    if x >= points[-1][0]:
        return points[-1][1]
    for i in range(len(points) - 1):
        x1, y1 = points[i]
        x2, y2 = points[i + 1]
        if x1 <= x <= x2:
            t = (x - x1) / (x2 - x1) if x2 > x1 else 0.0
            return y1 + t * (y2 - y1)
    return points[-1][1]


def _finite_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _score_metric(name: str, value: float) -> float | None:
    """把单个指标当前值映射到 0-100 fear-greed 量表。失败返回 None。"""
    value = _finite_float(value)
    if value is None:
        return None
    if name == "CNN Fear & Greed":
        return value if 0 <= value <= 100 else None
    if value <= 0:
        return None
    if name == "VIX":
        # 越低越贪婪。区间映射:8→100,12→90,15→75,20→50,25→30,30→10,40→0
        return _piecewise_linear(value, [(8, 100), (12, 90), (15, 75), (20, 50), (25, 30), (30, 10), (40, 0)])
    if name == "高收益债利差":
        # FRED 单位 %。越低越贪婪:2→90,3→75,4→50,5→35,6→20,8→5
        return _piecewise_linear(value, [(2, 90), (3, 75), (4, 50), (5, 35), (6, 20), (8, 5)])
    if name == "Shiller PE":
        # 历史均值约 17。<15 极度恐慌,>35 极度贪婪
        return _piecewise_linear(value, [(10, 5), (15, 15), (20, 35), (25, 50), (28, 65), (32, 80), (38, 95)])
    if name == "DXY":
        # 美元强对应风险资产偏弱(轻度恐慌),弱美元偏贪婪
        return _piecewise_linear(value, [(90, 75), (95, 60), (100, 50), (105, 35), (110, 20)])
    return None


VERDICT_THRESHOLDS = (
    (25.0, "极度恐慌"),
    (40.0, "偏冷"),
    (60.0, "中性"),
    (75.0, "偏热"),
    (100.1, "极度贪婪"),
)


def _verdict_from_score(score: float) -> str:
    for upper, label in VERDICT_THRESHOLDS:
        if score < upper:
            return label
    return "极度贪婪"


def score_sentiment(bundle: SentimentBundle) -> dict | None:
    """
    确定性加权打分。
    返回 { score: float 0-100, verdict: str, breakdown: list[(name, score, weight)] }。
    bundle 全部指标都失败时返回 None。
    """
    if not bundle or not bundle.metrics:
        return None

    breakdown: list[tuple[str, float, float]] = []
    weighted_sum = 0.0
    weight_total = 0.0
    valid_count = 0
    valid_primary_count = 0
    stale_count = 0
    seen_names: set[str] = set()
    for m in bundle.metrics:
        if m.error:
            continue
        current = _finite_float(m.current)
        if current is None:
            continue
        w = _WEIGHTS.get(m.name)
        if w is None:
            continue
        s = _score_metric(m.name, current)
        if s is None:
            continue
        if m.name in seen_names:
            logger.warning("sentiment.duplicate_metric name=%s", m.name)
            continue
        seen_names.add(m.name)
        # Collection enforces observation age. A cache hit is a transport
        # fact, not a change in market sentiment or evidence date.
        effective_weight = w
        weighted_sum += s * effective_weight
        weight_total += effective_weight
        valid_count += 1
        valid_primary_count += int(m.name in _PRIMARY_METRICS)
        stale_count += int(bool(m.stale_from))
        breakdown.append((m.name, round(s, 1), effective_weight))

    if (
        valid_primary_count == 0
        or valid_count < _MIN_VALID_METRICS
        or weight_total < _MIN_EFFECTIVE_WEIGHT
    ):
        logger.warning(
            "sentiment.insufficient_coverage valid=%d primary=%d "
            "effective_weight=%.3f stale=%d",
            valid_count, valid_primary_count, weight_total, stale_count,
        )
        return None

    score = weighted_sum / weight_total
    return {
        "score": round(score, 1),
        "verdict": _verdict_from_score(score),
        "breakdown": breakdown,
        "coverage": {
            "valid_metrics": valid_count,
            "valid_primary_metrics": valid_primary_count,
            "total_metrics": len(_WEIGHTS),
            "effective_weight_pct": round(weight_total * 100),
            "stale_metrics": stale_count,
        },
    }


# ──────────────────  LLM 写 argument(verdict 已固定,LLM 只解释)  ──────────────────

_SENTENCE_END_RE = re.compile(r"[。！？!?](?:[”’」』】])?")
_ENGLISH_INITIALISM_RE = re.compile(r"(?:\b[A-Za-z]\.){2,}$")
_ENGLISH_TITLE_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|No|Fig)\.$", re.IGNORECASE)


def _is_nonterminal_english_period(text: str, index: int) -> bool:
    """识别小数或英文缩写内部的点，避免输出 ``U.`` 一类残句。

    英文缩写的句末语义存在歧义；这里采取保守策略：只要缩写后仍有正文，
    就继续寻找下一个明确句点。多保留文字比截出无法阅读的半个缩写安全。
    """
    before = text[index - 1] if index > 0 else ""
    after = text[index + 1] if index + 1 < len(text) else ""
    if before.isdigit() and after.isdigit():
        return True
    if before.isalpha() and after.isalpha():
        return True

    remaining = text[index + 1:]
    if not remaining.strip():
        return False
    prefix = text[:index + 1]
    return bool(
        _ENGLISH_INITIALISM_RE.search(prefix)
        or _ENGLISH_TITLE_RE.search(prefix)
        or re.search(r"\b[A-Za-z]\.$", prefix)
    )


def one_sentence_summary(value: object) -> str:
    """把模型或历史缓存中的多句总结收束为第一句完整结论。"""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    # Publication boundary also covers old cached or model-generated wording.
    text = re.sub(r"[，；,;]?\s*指标变化不参与评分[。.!！]?", "", text).strip()
    if not text:
        return ""
    match = _SENTENCE_END_RE.search(text)
    if match:
        return text[:match.end()].strip()

    # 英文句点也可作为句末，但小数和缩写内部的点不能截断。
    for match in re.finditer(r"\.", text):
        if not _is_nonterminal_english_period(text, match.start()):
            return text[:match.end()].strip()
    return text

_TASK_INSTRUCTION = """只写一句完整中文总结，解释给定的市场情绪档位，不得拆成第二句。
选一到两个主要指标。写清名称、当前值和对应的情绪方向。CNN、VIX 为主，信用利差、DXY 只能作为辅助印证。
不拿变化幅度解释档位，不用过期读数，不复述总分，不得写"历史极值"等无依据的比较，不作预测或交易建议。
只返回 JSON 对象 {"argument":"一句话。"}。"""


def _format_input(b: SentimentBundle, fixed_verdict: str, score: float) -> str:
    def _fmt(value: float | None, unit: str) -> str:
        value = _finite_float(value)
        return "—" if value is None else f"{value:.2f}{unit}"

    lines: list[str] = [
        f"已固定档位:今日情绪 · {fixed_verdict}(加权分:{score:.1f}/100)",
        "",
        "4 指标明细:",
    ]
    for m in b.metrics:
        if m.name not in _WEIGHTS:
            continue
        if m.error:
            lines.append(f"- {m.name}: 数据获取失败 ({m.error})")
            continue
        cur = _fmt(m.current, m.unit)
        pri = _fmt(m.prior, m.unit)
        delta = "—"
        delta_value = _finite_float(m.delta)
        if delta_value is not None:
            delta = f"{delta_value:+.2f}{m.unit}"
        rating = f" [{m.rating}]" if m.rating else ""
        # stale_from 非空 = 沿用了 last-known-good 缓存,不是当天数据。
        # 让 LLM 在 argument 中淡化此指标(避免误导用户)。
        stale = f"(数据源故障,沿用 {m.stale_from} 的值)" if m.stale_from else ""
        lines.append(
            f"- {m.name}{rating}: 当前 {cur} | 上期 {pri} | 变化 {delta}{stale}"
            f" | 实际观测 {m.observed_at or '未知'} | 来源 {m.source or '未知'}"
        )
    scored = score_sentiment(b)
    if scored:
        lines.append("评分依据（只用当前值；上期值和变化不进入公式）：")
        lines.extend(f"- {name}: 情绪映射分 {value:.1f}，有效权重 {weight:.2f}"
                     for name, value, weight in scored["breakdown"])
        lines.append("解释应说明当前水平的方向与权重；不得以幅度小、同向变化推导中性。")
    return "\n".join(lines)


_JSON_RE = re.compile(r"\{[^{}]*\"argument\"[^{}]*\}", re.DOTALL)


def _parse_json(text: str) -> dict | None:
    """容错 JSON 解析:模型偶尔会包 markdown,strip 后再 parse"""
    cleaned = text.strip()
    # 去除 ``` 围栏
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # 尝试找 JSON 子串
        m = _JSON_RE.search(text)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                return None
    return None


def _deterministic_argument(bundle: SentimentBundle, verdict: str) -> str:
    scored = score_sentiment(bundle)
    if not scored:
        return _ARGUMENT_FALLBACK
    parts = []
    for name, value, _ in scored['breakdown']:
        if name not in _PRIMARY_METRICS:
            continue
        metric = next(m for m in bundle.metrics if m.name == name)
        label = "CNN 恐惧贪婪指数" if name == "CNN Fear & Greed" else name
        stamp = f"（沿用 {metric.stale_from}）" if metric.stale_from else ""
        direction = '偏冷' if value < 40 else '偏热' if value >= 60 else '中性'
        number = f"{metric.current:.2f}".rstrip('0').rstrip('.')
        parts.append(f"{label} {number}{metric.unit}{stamp}当前水平对应{direction}信号")
    return '，'.join(parts) + f"，综合来看，市场情绪处于{verdict}区间。"


def _argument_errors(text: str, bundle: SentimentBundle, verdict: str) -> list[str]:
    # A small explanatory sentence has no need for unsupported historical claims
    # or novel numbers. Check every metric clause against that metric, not a bag
    # of numbers from unrelated rows.
    errors = []
    if not text or len(text) > 110 or re.search(r"历史(?:极|新|最|高位|低位)|泡沫|今日|今天", text):
        errors.append("length_or_unsupported_claim")
    if re.search(r"DCA|触发概率|加仓|减仓|现金仓位|买入|卖出", text, re.I):
        errors.append("unsupported_strategy_claim")
    if any(label in text for _, label in VERDICT_THRESHOLDS if label != verdict):
        errors.append("verdict_mismatch")
    movement = r"幅度|同向|方向一致|变化|微降|微升|回升|升至|降至|回落|上升|下降|上涨|下跌"
    causal = r"故|所以|因此|因而|使(?=.{0,30}(?:加权分|评分|档位))|决定|导致"
    for clause in re.split(r'[；;。]', text):
        for match in re.finditer(causal, clause):
            prefix = clause[:match.start()]
            moves = list(re.finditer(movement, prefix))
            if moves and not re.search(r'当前水平|现值|当前值', prefix[moves[-1].end():]):
                errors.append('delta_cannot_explain_level_score')
    aliases = {"CNN Fear & Greed": r"CNN|恐惧.*?贪婪", "VIX": r"VIX",
               "DXY": r"DXY|美元指数", "高收益债利差": r"高收益债|信用利差", "Shiller PE": r"Shiller|席勒"}
    scored = score_sentiment(bundle)
    weights = {name: weight for name, _, weight in (scored or {}).get('breakdown', [])}
    primary_levels = {name: value for name, value, _ in (scored or {}).get('breakdown', [])
                      if name in _PRIMARY_METRICS}
    if (re.search(r'(?:CNN.{0,80}VIX|VIX.{0,80}CNN).{0,30}均处中性', text, re.I)
            and any(not 40 <= value < 60 for value in primary_levels.values())):
        errors.append('primary_levels_not_both_neutral')
    def verified_role(match):
        role, raw = match[1], match[2]
        value = float(raw)
        expected = (scored or {}).get('score')
        if expected is None or abs(value - expected) > .011:
            errors.append('unsupported_computed_number')
        return role
    text = re.sub(r'(总分|加权分|评分|得分|落在)(?:为|是|[:：])?\s*(\d+(?:\.\d+)?)', verified_role, text)
    def combined_weight(match):
        previous = text[:match.start()]
        references = sorted((m.start(), name) for name, alias in aliases.items()
                            for m in re.finditer(alias, previous, re.I))
        names = list(dict.fromkeys(name for _, name in reversed(references)))[:{'两': 2, '三': 3}[match[1]]]
        if len(names) != {'两': 2, '三': 3}[match[1]] or abs(float(match[2]) - sum(weights.get(n, 0) for n in names)) > .0051:
            errors.append('unsupported_weight')
        return match[1] + '者权重合计'
    text = re.sub(r'(两|三)者权重合计\s*(\d+(?:\.\d+)?)', combined_weight, text)
    mentioned = False
    metric_start = "|".join(aliases.values())
    last_metric = None
    for clause in re.split(r"[，,；;。]|、(?=(?:" + metric_start + r"))", text, flags=re.I):
        weight_match = re.search(r'权重(?:为|是)?\s*(\d+(?:\.\d+)?)', clause)
        if weight_match:
            names = [m.name for m in bundle.metrics if re.search(aliases.get(m.name, r"(?!)"), clause, re.I)]
            if not names and last_metric and re.fullmatch(r'\s*权重(?:为|是)?\s*\d+(?:\.\d+)?\s*', clause):
                names = [last_metric]
            if len(names) != 1 or abs(float(weight_match[1]) - weights.get(names[0], -1)) > .0051:
                errors.append('unsupported_weight')
            clause = clause[:weight_match.start()] + clause[weight_match.end():]
        numbers = re.findall(r"[+-]?\d+(?:\.\d+)?", clause)
        metrics = [m for m in bundle.metrics if re.search(aliases.get(m.name, r"(?!)"), clause, re.I)]
        last_metric = metrics[0].name if len(metrics) == 1 else None
        if numbers and len(metrics) != 1:
            errors.append("ambiguous_metric_numbers")
        for m in metrics:
            mentioned = True
            if m.error or _finite_float(m.current) is None:
                errors.append("unavailable_metric")
                continue
            if m.stale_from and ("参考" not in clause and "沿用" not in clause):
                errors.append("missing_carried_label")
            # Explicit roles must match their own field, not another number in
            # the same metric. Directional changes use a positive magnitude.
            for role, pattern, expected in (
                ('current', r'(?:当前|现值|现为|报)\s*([+-]?\d+(?:\.\d+)?)', m.current),
                ('prior', r'(?:上期|前值)\s*([+-]?\d+(?:\.\d+)?)', m.prior),
                ('delta', r'(?:回落|下降|下跌|收窄|微降|上升|上涨|走高|扩大|攀升|上行|微升|走阔)\s*([+-]?\d+(?:\.\d+)?)', abs(m.delta) if m.delta is not None else None),
            ):
                for match in re.finditer(pattern, clause):
                    if expected is None or abs(float(match[1]) - expected) > .011:
                        errors.append('wrong_' + role + '_value')
                    suffix = clause[match.end():].lstrip()
                    if suffix.startswith('%') and (m.unit != '%' or role == 'delta'):
                        errors.append('unsupported_change_unit')
            level_change = re.search(r"(?:从|由)\s*([+-]?\d+(?:\.\d+)?)%?\s*(?:微?升|微?降|回落|回升|走阔|收窄)至\s*([+-]?\d+(?:\.\d+)?)", clause)
            if level_change:
                if m.prior is None or abs(float(level_change[1]) - m.prior) > .011:
                    errors.append('wrong_prior_value')
                if abs(float(level_change[2]) - m.current) > .011:
                    errors.append('wrong_current_value')
            allowed = [m.current, m.prior, m.delta]
            if re.search(r"回落|下降|下跌|收窄|微降", clause) and m.delta is not None and m.delta < 0:
                allowed.append(abs(m.delta))
            if any(not any(v is not None and abs(float(n) - v) <= .011 for v in allowed) for n in numbers):
                errors.append("unsupported_number")
            if re.search(r"回落|下降|下跌|收窄|微降", clause) and (m.delta is None or m.delta >= 0):
                errors.append("wrong_down_direction")
            if re.search(r"上升|上涨|走高|扩大|攀升|上行|微升|走阔", clause) and (m.delta is None or m.delta <= 0):
                errors.append("wrong_up_direction")
    if not mentioned:
        errors.append("no_metric")
    return list(dict.fromkeys(errors))


def _argument_supported(text: str, bundle: SentimentBundle, verdict: str) -> bool:
    return not _argument_errors(text, bundle, verdict)


def _primary_readings(bundle: SentimentBundle, scored: dict) -> str:
    """Compare contemporaneous published readings using the same mapping as the gauge."""
    levels = {name: value for name, value, _ in scored["breakdown"]}
    names = ("CNN Fear & Greed", "VIX")
    metrics = [m for m in bundle.metrics if m.name in names and not m.error]
    if len(metrics) != 2 or not all(name in levels for name in names):
        return ""
    if any(m.stale_from or not m.observed_at or m.unit for m in metrics):
        return ""
    if metrics[0].observed_at != metrics[1].observed_at:
        return ""
    readings = {m.name: f"{m.current:.2f}" for m in metrics}
    labels = ["偏谨慎" if levels[n] < 40 else "偏乐观" if levels[n] >= 60 else "中性" for n in names]
    first = f"CNN 恐惧与贪婪指数（{readings[names[0]]}）"
    second = f"VIX（{readings[names[1]]}）"
    if labels[0] == labels[1]:
        return f"{first}和{second}均显示市场情绪{labels[0]}。"
    return f"{first}处于{labels[0]}区间，{second}显示市场情绪{labels[1]}。"


def judge(
    bundle: SentimentBundle, *, client: LLMClient
) -> dict | None:
    """
    返回 {verdict, argument, score, breakdown}:
    - verdict 由确定性加权打分决定(同输入永远同档位)
    - 两项主指标均有观测日期且未沿用缓存时，直接比较各自的映射方向。其余走受控解释。
    - LLM 失败时仍返回算法结果,argument 退回模板默认。
    """
    scored = score_sentiment(bundle)
    if not scored:
        return None
    verdict_label = scored["verdict"]
    score = scored["score"]
    description = _primary_readings(bundle, scored)
    if description:
        return {
            **scored, "verdict": f"今日情绪 · {verdict_label}", "argument": description,
            "argument_fallback": False, "argument_error": None, "argument_rejections": [],
        }
    payload = _format_input(bundle, verdict_label, score)
    argument = ""
    last_error: str | None = None
    rejections = []
    for attempt in range(1, _MAX_ARGUMENT_ATTEMPTS + 1):
        task_instruction = _TASK_INSTRUCTION
        if attempt > 1:
            task_instruction += "\n上一次输出无效；这次只输出包含 argument 的 JSON 对象。"
        if rejections:
            task_instruction += "\n上次校验失败：" + ", ".join(rejections[-1]["reasons"]) + "。每个分句只说明一个指标，引用输入中的数值及涨跌方向，不添加其他档位或历史判断。"
        resp = client.chat(
            payload,
            task_extra=task_instruction, task_only=True,
            max_tokens=320,
            temperature=0.1,
            timeout=20,
            thinking=False,
        )
        if resp.text:
            data = _parse_json(resp.text)
            if data and "argument" in data and str(data["argument"]).strip():
                candidate = one_sentence_summary(data["argument"])
                reasons = _argument_errors(candidate, bundle, verdict_label)
                if not reasons:
                    argument = candidate
                    break
                last_error = "UnsupportedArgument"
                safe_candidate = re.sub(r"[\w.+-]+@[\w.-]+", "[email]", candidate)[:300]
                rejections.append({"attempt": attempt, "reasons": reasons, "candidate": safe_candidate})
                logger.warning("sentiment_judge.unsupported_argument attempt=%d reasons=%s", attempt, reasons)
                continue
            last_error = "InvalidJSONOrEmptyArgument"
            logger.warning(
                "sentiment_judge.parse_failed attempt=%d/%d text=%r",
                attempt, _MAX_ARGUMENT_ATTEMPTS, resp.text[:200],
            )
        else:
            last_error = resp.error or "EmptyOutput"
            logger.warning(
                "sentiment_judge.llm_failed attempt=%d/%d reason=%s",
                attempt, _MAX_ARGUMENT_ATTEMPTS, last_error,
            )

    argument_fallback = not argument
    if argument_fallback:
        argument = _deterministic_argument(bundle, verdict_label)

    logger.info(
        "sentiment_judge.ok verdict=%r score=%.1f argument_chars=%d",
        verdict_label, score, len(argument),
    )
    return {
        "verdict": f"今日情绪 · {verdict_label}",
        "argument": argument,
        "score": score,
        "breakdown": scored["breakdown"],
        "coverage": scored["coverage"],
        "argument_fallback": argument_fallback,
        "argument_error": last_error if argument_fallback else None,
        "argument_rejections": rejections,
    }
