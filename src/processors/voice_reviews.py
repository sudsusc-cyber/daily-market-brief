"""Skip unchanged declines and verbatim news already covered in other sections."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime
from pathlib import Path

from src.utils.dates import to_beijing

logger = logging.getLogger(__name__)
_LIMIT = 800  # Up to 19 people × 5 headlines × 7 days, plus alternate sources.


def review_key(person, item, excerpt, rubric):
    """Scope a decline to the exact original material. No translation or article is saved."""
    material = [
        person, rubric, item.url, item.source, item.title, excerpt,
        getattr(item, "snippet", ""), getattr(item, "source_body", ""),
        str(getattr(item, "published_at", "")), str(getattr(item, "source_published_at", "")),
    ]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False).encode()).hexdigest()


def report_key(excerpt, source, when):
    """Match full source sentences, never a URL, a partial quote or a paraphrase."""
    if not excerpt or not when:
        return None
    try:
        instant = datetime.fromisoformat(when.replace("Z", "+00:00")) if isinstance(when, str) else when
        if instant.tzinfo is None:
            return None
        day = to_beijing(instant).date()
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None
    text = " ".join(excerpt.split()).casefold()
    if source:
        text = re.sub(r"\s+[-–—|]\s+" + re.escape(source.casefold()) + r"$", "", text)
    text = text.translate(str.maketrans("‘’“”", "\u0027\u0027\u0022\u0022"))
    # Ignore only a narrow grammatical variant in otherwise identical long
    # syndicated headlines. Keep all other words, signs and quantities intact.
    if len(text.split()) >= 14:
        text = re.sub(r"\b(cost|risk)s(?= of\b)", r"\1", text)
    return hashlib.sha256(f"covered:{day}:{text}".encode()).hexdigest()


class VoiceReviews:
    """A bounded negative cache separate from delivery and publication history."""

    def __init__(self, path: Path):
        self.path = path
        self.records: dict[str, date] = {}
        try:
            records = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (ValueError, OSError):
            logger.warning("voice_reviews.unreadable")
            return
        if not isinstance(records, dict):
            return
        for key, value in list(records.items())[-_LIMIT:]:
            if not re.fullmatch("[0-9a-f]{64}", key):
                continue
            try:
                self.records[key] = date.fromisoformat(value)
            except (ValueError, TypeError):
                continue

    def cover_reports(self, rows, today: date):
        """Only call with the final evidence of sections selected before voices."""
        for row in rows:
            key = report_key(row.get("excerpt"), row.get("source_name"), row.get("published_at"))
            if key:
                self.record(key, today)

    def contains(self, key: str, today: date) -> bool:
        previous = self.records.get(key)
        return previous is not None and 0 <= (today - previous).days < 7

    def record(self, key: str, today: date):
        self.records[key] = today

    def commit(self, today: date):
        if not self.records:
            return
        entries = sorted((day, key) for key, day in self.records.items() if self.contains(key, today))
        saved = {key: day.isoformat() for day, key in entries[-_LIMIT:]}
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(saved), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            # A missing optimization never changes a successful delivery.
            logger.warning("voice_reviews.write_failed")
