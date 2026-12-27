"""Recheck the assembled issue against the evidence, outside the model.

The unit of failure is a self-contained piece of copy (a linked section or
a single voice/lab item). Unrelated sections and market data still publish.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from src.processors.editorial_rules import RULESET, meaning_issues, prose_issues
from src.processors.html_safe import is_safe_url
from src.processors.thesis.extractor import _verified_grounding_row
from src.processors.voice_reviews import report_key
from src.renderer.news_prose import sentence_end


def _urls(row):
    return [row["url"], *(support["url"] for support in row.get("supporting_sources", []))]


def _check_blocks(section, soup, rows, errors):
    """Match the complete visible copy and the citations in each local group."""
    remaining = list(reversed(rows))
    tag = "div" if section == "company" else "p"
    blocks = soup.find_all(tag, recursive=False)
    if not blocks or soup.get_text(strip=True) != "".join(p.get_text(strip=True) for p in blocks):
        errors.add("unverified_copy")
    for block in blocks:
        refs = block.select("sup a")
        expected = []
        linked = []
        if section == "company":
            name = block.find("span", recursive=False).get_text(strip=True)
            expected.extend([name, "│"])
            while remaining and " / ".join(remaining[-1]["presentation_companies"]) == name:
                row = remaining.pop()
                expected.append(sentence_end(row["output_text"]))
                urls = set(_urls(row))
                local = refs[len(linked) : len(linked) + len(urls)]
                if {a.get("href") for a in local} != urls:
                    errors.add("source_mismatch")
                linked.extend(local)
                expected.extend(a.get_text(strip=True) for a in local)
        else:
            heading = block.select_one("[data-macro-heading]").get_text(strip=True)
            expected.append(heading)
            for fact in block.select("[data-macro-fact]"):
                if not remaining:
                    errors.add("unverified_copy")
                    break
                row = remaining[-1]
                topic = row["macro_topic"]
                labels = {"宏观观察" if topic == "其他宏观" else topic}
                if topic.endswith("数据"):
                    labels.add(topic[:-2] + "观察")
                text = row["output_text"].rstrip()
                if text[-1:] not in "。！？!?":
                    text = text.rstrip(".") + "。"
                if (
                    heading not in {label + "。" for label in labels}
                    or fact.get_text(strip=True) != text
                ):
                    errors.add("unverified_copy")
                antecedent = row.get("macro_context_antecedent")
                if antecedent and not any(antecedent in prior for prior in expected[1:]):
                    errors.add("unverified_copy")
                expected.append(text)
                # Equivalent reports may share a single visible fact.
                urls = []
                while (
                    remaining
                    and remaining[-1]["macro_topic"] == topic
                    and remaining[-1]["output_text"] == row["output_text"]
                ):
                    urls.extend(_urls(remaining.pop()))
                local = refs[len(linked) : len(linked) + len(urls)]
                if [a.get("href") for a in local] != urls:
                    errors.add("source_mismatch")
                linked.extend(local)
            expected.extend(a.get_text(strip=True) for a in linked)
        if not linked or len(linked) != len(refs):
            errors.add("source_mismatch")
        if block.get_text(strip=True) != "".join(expected):
            errors.add("unverified_copy")
    if remaining:
        errors.add("unverified_copy")


def _overlapping_coverage(rows) -> bool:
    """Flag repeated market context without equating or merging different facts."""
    seen = {}
    for row in rows:
        event = row.get("macro_event") or {}
        family, subject = event.get("family"), event.get("object")
        if not subject or not family or family == "unknown":
            continue
        key = (row.get("macro_topic"), family, subject.casefold(), event.get("actor"),
               tuple(event.get("geography", ())), tuple(event.get("time", ())))
        # Identical reports share one fact by design. Only review separate facts.
        if seen.setdefault(key, row["output_text"]) != row["output_text"]:
            return True
    return False


@dataclass
class EditionReview:
    checks: list[dict] = field(default_factory=list)
    _covered: dict[str, str] = field(default_factory=dict)

    def accept(self, section: str, obj) -> bool:
        """Check exactly what goes into the template, including the source list."""
        if obj is None or getattr(obj, "is_silence", False):
            return True
        try:
            return self._check(section, obj)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError):
            self.checks.append(
                {"section": section, "rows": 0, "reject": ["invalid_evidence"], "review": []}
            )
            return False

    def _check(self, section, obj):
        errors, notes = set(), set()
        rows = getattr(obj, "evidence", None) or []
        if not rows:
            errors.add("missing_evidence")
        for row in rows:
            if not all(
                isinstance(row[key], str) and row[key].strip()
                for key in (
                    "url",
                    "excerpt",
                    "validated_text",
                    "output_text",
                    "original_title",
                    "mode",
                )
            ):
                errors.add("invalid_evidence")
        urls = {url for row in rows for url in _urls(row)}
        if section in ("company", "macro"):
            soup = BeautifulSoup(obj.summary_html, "html.parser")
            linked = {(a.get_text(strip=True), a.get("href")) for a in soup.select("sup a")}
            listed = {(f"[{fn.index}]", fn.url) for fn in obj.footnotes}
            _check_blocks(section, soup, rows, errors)
            if (
                linked != listed
                or {url for _, url in listed} != urls
                or len({fn.index for fn in obj.footnotes}) != len(obj.footnotes)
                or len(soup.select("a")) != len(soup.select("sup a"))
            ):
                errors.add("source_mismatch")
            if section == "macro":
                if _overlapping_coverage(rows):
                    notes.add("overlapping_market_context")
                for p in soup.find_all("p"):
                    # A topic title is not a common antecedent for separate events.
                    facts = p.select("[data-macro-fact]")
                    if len(facts) > 1 and any(
                        "dangling_reference" in prose_issues(f.get_text(strip=True))
                        for f in facts[1:]
                    ):
                        notes.add("check_event_reference")
        else:
            if {obj.source_url} != urls:
                errors.add("source_mismatch")
            if obj.text != "；".join(dict.fromkeys(row["output_text"] for row in rows)):
                errors.add("unverified_copy")
        if any(not url or not is_safe_url(url) for url in urls):
            errors.add("unsafe_source")

        keys = set()
        for row in rows:
            if not _verified_grounding_row(obj, row):
                errors.add("unverified_copy")
            if section == "figures" and not row.get("speaker_attribution"):
                errors.add("missing_speaker")
            if row.get("mode") == "checked_translation":
                errors.update(meaning_issues(row["excerpt"], row["validated_text"]))
            notes.update(prose_issues(row.get("output_text", "")))
            key = report_key(row.get("excerpt"), row.get("source_name"), row.get("published_at"))
            if key:
                keys.add(key)
                if key in self._covered and self._covered[key] != section:
                    notes.add("same_report_in_" + self._covered[key])
        if not errors:
            self._covered.update(dict.fromkeys(keys, section))
        self.checks.append(
            {
                "section": section,
                "rows": len(rows),
                "reject": sorted(errors),
                "review": sorted(notes),
            }
        )
        return not errors

    def audit(self) -> dict:
        return {
            "rules": RULESET,
            "checks": self.checks,
            "rejected": sum(bool(r["reject"]) for r in self.checks),
            "review": sum(bool(r["review"]) for r in self.checks),
        }
