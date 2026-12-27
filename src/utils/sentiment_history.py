"""温度计前值只取上一应刊日已投递的同口径综合分。"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from src.utils.holidays import should_send_today

logger = logging.getLogger(__name__)
_FILE = "sentiment_history.json"


class _Score(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    edition: date
    score: float = Field(ge=0, le=100)
    weights: dict[str, Annotated[float, Field(gt=0, le=1)]] = Field(min_length=2)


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
        return _Score(edition=today, score=verdict["score"], weights=weights)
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


def previous_score(state_dir: Path, today: date, verdict: dict | None) -> float | None:
    current = _snapshot(today, verdict)
    prior = _load(state_dir / _FILE)
    if not current or not prior or prior.weights != current.weights:
        return None
    # 周末和美股假期跳过。中间有应刊日却未取得那一期的分数时，留空。
    for offset in range(1, 8):
        day = today - timedelta(days=offset)
        if should_send_today(day)[0]:
            return prior.score if prior.edition == day else None
    return None


def save_score(state_dir: Path, today: date, verdict: dict | None) -> None:
    """同日保留首发。缓存不可用不影响投递，也不修改原有状态文件。"""
    current = _snapshot(today, verdict)
    path = state_dir / _FILE
    prior = _load(path)
    if not current or (prior and prior.edition == today):
        return
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(current.model_dump_json(), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("sentiment_history.save_failed type=%s", type(exc).__name__)
