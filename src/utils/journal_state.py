"""只保存新版已刊的信号与分数。缺少连续可比的快照时，邮件只报现状。"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.utils.holidays import should_send_today

if TYPE_CHECKING:
    from src.collectors.stocks import StockSignal

logger = logging.getLogger(__name__)
_FILE = "journal_v2.json"


class _Issue(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    version: Literal["v2"]
    edition: date
    score: float | None = Field(ge=0, le=100)
    weights: dict[str, float]
    signals: dict[str, Literal["DCA", "LUMP_SUM", "NONE"] | None]


def _weights(verdict: dict | None) -> dict[str, float]:
    # 数据源缺失时评分权重会重新归一化，两次使用的指标或权重不一致就不比。
    return {name: weight for name, _, weight in (verdict or {}).get("breakdown", [])}


def _load(path: Path) -> _Issue | None:
    try:
        return _Issue.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("journal.load_failed type=%s", type(exc).__name__)
        return None


def read_previous_issue(state_dir: Path, today: date, verdict: dict | None) -> dict | None:
    """只认上一个应发刊日，避免漏发或切回原版后把几期变化误报为当天变化。"""
    prior = _load(state_dir / _FILE)
    if prior is None:
        return None
    days = (today - prior.edition).days
    if not 1 <= days <= 7 or not should_send_today(prior.edition)[0]:
        return None
    if any(should_send_today(today - timedelta(days=n))[0] for n in range(1, days)):
        return None
    return {
        "date": prior.edition.isoformat(),
        "score": prior.score if prior.weights and prior.weights == _weights(verdict) else None,
        "signals": prior.signals,
    }


def save_issue(
    state_dir: Path, today: date, signals: list[StockSignal], verdict: dict | None
) -> None:
    """在正式首发获 SMTP 接受后调用。快照非投递凭据，写入失败不影响已发状态。"""
    path = state_dir / _FILE
    prior = _load(path)
    if prior is not None and prior.edition == today:
        return
    try:
        issue = _Issue(
            version="v2",
            edition=today,
            score=(verdict or {}).get("score"),
            weights=_weights(verdict),
            signals={
                s.holding.ticker: None if s.error or s.last_close is None else s.signal
                for s in signals
            },
        )
        state_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(issue.model_dump_json(), encoding="utf-8")
        tmp.replace(path)
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("journal.save_failed type=%s", type(exc).__name__)
