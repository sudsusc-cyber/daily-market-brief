"""朝闻录新版的首屏数据。使用已发布的信号和评分，不再判定一次策略。"""

from __future__ import annotations

import math
from dataclasses import dataclass

from src.collectors.stocks import StockSignal
from src.processors.sentiment_judge import VERDICT_THRESHOLDS

_ZONE = {"DCA": "定投区", "LUMP_SUM": "大额区", "NONE": "未触线"}


@dataclass(frozen=True)
class Distance:
    ticker: str
    period: str
    kind: str
    signal: str
    pct: float


def _distance(stock: StockSignal) -> Distance | None:
    # 带星号的观察线不能用于排名。标的已触线时只展示它所在的档位。
    if stock.error or stock.signal not in _ZONE or not stock.last_close or stock.last_close <= 0:
        return None
    lines = stock.buy_lines
    if any(
        not line["value"]
        or line["value"] <= 0
        or not math.isfinite(line["value"])
        or line["delta"] is None
        or not math.isfinite(line["delta"] * 100)
        for line in lines
    ):
        return None
    if stock.signal == "LUMP_SUM":
        line = lines[-1]
    elif stock.signal == "DCA":
        line = lines[0]
    else:
        line = min(lines, key=lambda item: item["delta"])
    kind = "大额" if line is lines[-1] else "定投"
    return Distance(stock.holding.ticker, line["label"], kind, stock.signal, line["delta"] * 100)


def _tickers(tickers: list[str]) -> str:
    if len(tickers) > 3:
        return "、".join(tickers[:2]) + f" 等 {len(tickers)} 只"
    return "、".join(tickers)


def _positions(signals: list[StockSignal], prior: dict) -> dict:
    valid, missing, restored, changed = [], [], [], []
    before = prior.get("signals", {})
    for stock in signals:
        item = _distance(stock)
        if item is None:
            missing.append(stock.holding.ticker)
            continue
        valid.append(item)
        if item.ticker not in before:
            continue
        old = before[item.ticker]
        if old is None:
            restored.append(item.ticker)
        elif old in _ZONE and old != item.signal:
            changed.append(item)

    active = [item for item in valid if item.signal != "NONE"]
    nearest = min(
        (item for item in valid if item.signal == "NONE"), key=lambda item: item.pct, default=None
    )
    # 变动优先，随后按所在档位和偏离程度排列。至多三行，完整数据保留在文末。
    ordered = sorted(active, key=lambda item: (item.signal != "LUMP_SUM", item.pct))
    rows = list(dict.fromkeys([*changed, *ordered, *([nearest] if nearest else [])]))[:3]
    # 平日共享 ±20% 量程，缺数时不把 2% 的偏离放大。极端值不截断。
    peak = max((abs(item.pct) for item in rows), default=0)
    scale = max(20, math.ceil(peak / 10) * 10)

    notes = []
    if missing:
        notes.append(f"{_tickers(missing)} 数据暂缺")
    if restored:
        notes.append(f"{_tickers(restored)} 数据恢复")
    if changed:
        for item in changed[:3]:
            old = before[item.ticker]
            detail = "已离开" + _ZONE[old] if item.signal == "NONE" else "转入" + _ZONE[item.signal]
            notes.append(f"{item.ticker} {detail}")
        if len(changed) > 3:
            notes.append(f"共 {len(changed)} 只信号变化")
    elif valid:
        same = all(before.get(item.ticker) == item.signal for item in valid)
        if not active:
            notes.append(("其余 " if missing else "") + f"{len(valid)} 只均未触线")
        elif same:
            notes.append(("其余" if missing else "") + "持仓信号未变")
        elif {item.ticker for item in active} != set(restored) or len(active) > 3:
            notes.extend(
                f"{count} 只在{_ZONE[zone]}"
                for zone in ("LUMP_SUM", "DCA")
                if (count := sum(item.signal == zone for item in active))
            )
    if nearest and nearest in rows and not changed and not missing and len(notes) < 2:
        notes.append(
            f"未触线的标的中，{nearest.ticker} 最接近{nearest.kind}线"
            if active
            else f"{nearest.ticker} 离{nearest.kind}线最近"
        )
    return {"rows": rows, "scale": scale, "summary": "。".join(notes) + "。" if notes else ""}


def build_journal(
    signals: list[StockSignal], gauge: dict | None, previous_issue: dict | None
) -> dict:
    prior = previous_issue or {}
    journal = _positions(signals, prior)
    mood = ""
    if gauge:
        mood = f"市场情绪{gauge['label']}，{gauge['score_display']} 分。"
        old = prior.get("score")
        if type(old) in (int, float) and 0 <= old <= 100:
            previous_label = next(label for upper, label in VERDICT_THRESHOLDS if old < upper)
            delta = round(gauge["score"] - old, 1)
            change = f"{delta:+.1f}" if delta else "持平"
            journal.update(previous=old, previous_label=previous_label, change=change)
            movement = (
                f"由{previous_label}转为{gauge['label']}"
                if gauge["label"] != previous_label
                else f"仍为{gauge['label']}"
            )
            difference = f"{'升' if delta > 0 else '降'} {abs(delta):.1f} 分" if delta else "持平"
            mood = f"情绪{movement}，较上期{difference}。"
    journal["preheader"] = (mood + journal["summary"]) or "朝闻录 · 今日动态"
    return journal
