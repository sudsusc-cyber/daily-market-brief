"""Compare like-for-like closing signals. An unknown observation never means NONE."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from src.collectors.stocks import SignalKind, StockSignal, _judge_signal
from src.config import BuyLine
from src.utils.holidays import previous_edition, should_send_today

_FILE = "signal_history.json"
logger = logging.getLogger(__name__)


class _Signal(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    dca: BuyLine | None
    lump: BuyLine
    kind: SignalKind


class _Edition(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    edition: date
    signals: dict[str, _Signal]


def verified(row: StockSignal) -> bool:
    if row.error is not None:
        return False
    try:
        return row.signal == _judge_signal(
            row.last_close, row.sma_120, row.sma_200,
            ticker=row.holding.ticker, sma_250d=row.sma_250d,
        )
    except (AttributeError, ArithmeticError, TypeError, ValueError):
        return False


def _snapshot(today: date, signals: list[StockSignal]) -> _Edition:
    expected_close = (today - timedelta(days=1)).isoformat()
    return _Edition(edition=today, signals={
        row.holding.ticker: _Signal(dca=row.strategy.dca_line, lump=row.strategy.lump_line, kind=row.signal)
        for row in signals
        if getattr(row, "observed_at", None) == expected_close and verified(row)
    })


def _load(path: Path) -> _Edition | None:
    try:
        return _Edition.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("signal_history.unavailable type=%s", type(exc).__name__)
        return None


def signal_changes(state_dir: Path, today: date, signals: list[StockSignal]) -> dict[str, str]:
    prior = _load(state_dir / _FILE)
    if not prior or prior.edition != previous_edition(today):
        return {}
    changes = {}
    for ticker, new in _snapshot(today, signals).signals.items():
        old = prior.signals.get(ticker)
        if not old or (new.dca, new.lump) != (old.dca, old.lump) or old.kind == new.kind:
            continue
        if old.kind == "NONE":
            changes[ticker] = "新触发"
        elif new.kind == "NONE":
            changes[ticker] = "已解除"
        else:
            changes[ticker] = "转为大额" if new.kind == "LUMP_SUM" else "转为定投"
    return changes


def save_signals(state_dir: Path, today: date, signals: list[StockSignal]) -> None:
    path = state_dir / _FILE
    prior = _load(path)
    if not should_send_today(today)[0] or (prior and prior.edition >= today):
        return
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(_snapshot(today, signals).model_dump_json(), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("signal_history.save_failed type=%s", type(exc).__name__)
