"""温度计前值只取上一应刊日已投递的同口径综合分。"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from src.processors.sentiment_judge import _verdict_from_score
from src.utils.holidays import previous_edition, should_send_today

logger = logging.getLogger(__name__)
_FILE = "sentiment_history.json"


class _Score(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    edition: date
    score: float = Field(ge=0, le=100)
    weights: dict[str, Annotated[float, Field(gt=0, le=1)]] = Field(min_length=2)
    # 老缓存没有分项分数。仍可显示前值，但不倒推变化原因。
    levels: dict[str, Annotated[float, Field(ge=0, le=100)]] | None = None


def _snapshot(today: date, verdict: dict | None) -> _Score | None:
    if not verdict or not should_send_today(today)[0]:
        return None
    try:
        if verdict.get("coverage", {}).get("stale_metrics"):
            return None
        rows = verdict["breakdown"]
        weights = {name: weight for name, _, weight in rows}
        if len(weights) != len(rows):
            return None
        return _Score(edition=today, score=verdict["score"], weights=weights,
                      levels={name: score for name, score, _ in rows})
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _load(path: Path) -> _Score | None:
    try:
        return _Score.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("sentiment_history.load_failed type=%s", type(exc).__name__)
        return None


def _consistent(snapshot: _Score) -> bool:
    if not snapshot.levels or snapshot.levels.keys() != snapshot.weights.keys():
        return False
    total = sum(snapshot.weights.values())
    reconstructed = sum(snapshot.levels[k] * w for k, w in snapshot.weights.items()) / total
    # 分项和总分各自四舍五入至一位小数。
    return abs(reconstructed - snapshot.score) <= 0.100001


def _explain(prior: _Score, current: _Score) -> str | None:
    if not _consistent(prior) or not _consistent(current):
        return None
    delta = round(current.score - prior.score, 1)
    label = _verdict_from_score(current.score)
    if delta == 0:
        return f"综合分与前值持平，处于{label}区间。"
    move = "上升" if delta > 0 else "回落"
    band = "仍处于" if label == _verdict_from_score(prior.score) else "转入"
    summary = f"综合分较前值{move} {abs(delta):.1f} 分，{band}{label}区间"
    # 只解释与净变动同向、且超过舍入噪声的贡献。逆向指标先换回读数方向。
    metrics = {"CNN Fear & Greed": ("CNN 指数", 1), "VIX": ("VIX", -1),
               "DXY": ("美元指数", -1), "高收益债利差": ("高收益债利差", -1)}
    if not current.weights.keys() <= metrics.keys():
        return summary + "。"
    drivers = []
    total = sum(current.weights.values())
    for name, weight in current.weights.items():
        change = current.levels[name] - prior.levels[name]
        contribution = change * weight / total
        if contribution * delta <= 0 or abs(contribution) < 0.1:
            continue
        display, direction = metrics[name]
        up = direction * change > 0
        verb = ("走阔" if up else "收窄") if name == "高收益债利差" else ("上升" if up else "回落")
        drivers.append((abs(contribution), display + verb))
    drivers.sort(reverse=True)
    if not drivers:
        return summary + "。"
    main = [name for size, name in drivers[:2] if size >= drivers[0][0] * 0.25]
    return summary + "，主要受" + "和".join(main) + "影响。"


def compare_sentiment(state_dir: Path, today: date, verdict: dict | None) -> tuple[float | None, str | None]:
    current = _snapshot(today, verdict)
    prior = _load(state_dir / _FILE)
    if (not current or not prior or prior.weights != current.weights
            or prior.edition != previous_edition(today)):
        return None, None
    return prior.score, _explain(prior, current)


def previous_score(state_dir: Path, today: date, verdict: dict | None) -> float | None:
    return compare_sentiment(state_dir, today, verdict)[0]


def save_score(state_dir: Path, today: date, verdict: dict | None) -> None:
    """同日保留首发。缓存不可用不影响投递，也不修改原有状态文件。"""
    current = _snapshot(today, verdict)
    path = state_dir / _FILE
    prior = _load(path)
    if not current or (prior and prior.edition >= today):
        return
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(current.model_dump_json(), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("sentiment_history.save_failed type=%s", type(exc).__name__)
