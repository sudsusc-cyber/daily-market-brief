"""Yahoo Finance 分发的 Morningstar 报告：首页公允价值核验与回退。"""

from __future__ import annotations

import json
import logging
import math
import re
import shutil
import subprocess
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

if TYPE_CHECKING:
    import pyvips

    from src.valuation.morningstar import MorningstarFairValue, MorningstarSecurity

logger = logging.getLogger(__name__)

_SEARCH_URLS = (
    "https://query2.finance.yahoo.com/v1/finance/search",
    "https://query1.finance.yahoo.com/v1/finance/search",
)
_REPORT_URL = "https://finance.yahoo.com/research/reports/{report_id}/"
_SNAPSHOT_RE = re.compile(r'snapshotUrl\\?"\s*:\s*\\?"([^"\s]+)', re.I)
_VALUE_RE = re.compile(r"\b(\d{1,4}(?:[.,]\d{2})?)\s*(USD|HKD)(?![A-Z])", re.I)
_USER_AGENT = "daily-market-brief/1.0 (+Morningstar-report-validation)"
_MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
_MAX_SNAPSHOT_PIXELS = 20_000_000

# Discovery hints only; amounts must still be read from the actual report.
_REPORT_HINTS = {
    "MCO": "MS_0P000003P7_AnalystReport_1788555048000",
    "COST": "MS_0P000001IK_AnalystReport_1790633686000",
}

# 2026-08-29 逐只核验的 Yahoo/Morningstar 报告基线。搜索接口只负责发现比
# 基线更晚的报告；搜索临时限流时仍可读取这份已核验报告，而不是让备源失效。
_CURATED_REPORTS: dict[str, tuple[str, int, str]] = {
    "MSFT": (
        "MS_0P000003MH_AnalystReport_1785457664000",
        1785457664000,
        "0P000003MH_20260730194949.jpg",
    ),
    "COST": (
        "MS_0P000001IK_AnalystReport_1780026172000",
        1780026172000,
        "0P000001IK_20260528224402.jpg",
    ),
    "AAPL": (
        "MS_0P000000GY_AnalystReport_1785885746000",
        1785885746000,
        "0P000000GY_20260804184856.jpg",
    ),
    "NVDA": (
        "MS_0P000003RE_AnalystReport_1787800705000",
        1787800705000,
        "0P000003RE_20260826221937.jpg",
    ),
    "TSM": (
        "MS_0P000005AR_AnalystReport_1784245434000",
        1784245434000,
        "0P000005AR_20260716184620.jpg",
    ),
    "MCO": (
        "MS_0P000003P7_AnalystReport_1785162536000",
        1785162536000,
        "0P000003P7_20260727093002.jpg",
    ),
    "GOOG": (
        "MS_0P00012BBI_AnalystReport_1784780369000",
        1784780369000,
        "0P00012BBI_20260722235926.jpg",
    ),
    "BRK.B": (
        "MS_0P000000RD_AnalystReport_1786927320000",
        1786927320000,
        "0P000000RD_20260816194330.jpg",
    ),
    "KO": (
        "MS_0P000001BW_AnalystReport_1785267026000",
        1785267026000,
        "0P000001BW_20260728143117.jpg",
    ),
    "AXP": (
        "MS_0P000000CU_AnalystReport_1784906237000",
        1784906237000,
        "0P000000CU_20260724101823.jpg",
    ),
    "MA": (
        "MS_0P00005U6B_AnalystReport_1785421221000",
        1785421221000,
        "0P00005U6B_20260730092148.jpg",
    ),
    "LIN": (
        "MS_0P000004FA_AnalystReport_1785814581000",
        1785814581000,
        "0P000004FA_20260803230129.jpg",
    ),
}


class YahooMorningstarProvider:
    """读取 Yahoo 合法分发的 Morningstar 报告缩略图，不需要用户登录。"""

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        session: requests.Session | None = None,
        tesseract_path: str | None = None,
    ) -> None:
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", _USER_AGENT)
        self.tesseract_path = tesseract_path or shutil.which("tesseract")
        self._last_search_at: float | None = None
        self._search_disabled_reason: str | None = None
        self.discovery_diagnostics: dict[str, dict[str, object]] = {}

    def _search(self, params: Mapping[str, object]) -> Mapping[str, object]:
        if self._search_disabled_reason:
            raise ValueError(self._search_disabled_reason)
        errors: list[str] = []
        for attempt in range(2):
            for url in _SEARCH_URLS:
                if self._last_search_at is not None:
                    elapsed = time.monotonic() - self._last_search_at
                    if elapsed < 0.5:
                        time.sleep(0.5 - elapsed)
                try:
                    response = self.session.get(url, params=params, timeout=min(self.timeout, 12.0))
                except requests.RequestException as exc:
                    errors.append(f"{url}: {type(exc).__name__}")
                    continue
                self._last_search_at = time.monotonic()
                if response.status_code in {429, 500, 502, 503, 504}:
                    errors.append(f"{url}: HTTP {response.status_code}")
                    continue
                response.raise_for_status()
                payload = response.json()
                if isinstance(payload, Mapping) and payload.get("researchReports"):
                    return payload
                errors.append(f"{url}: 未返回研究报告")
            if attempt < 1:
                time.sleep(2**attempt)
        reason = "Yahoo 搜索失败: " + "; ".join(errors[-4:])
        # One empty issuer result does not prove that the entire batch is down.
        if any("HTTP 429" in error for error in errors):
            self._search_disabled_reason = reason
        raise ValueError(reason)

    def _index_reports(self, security: MorningstarSecurity) -> list[Mapping[str, object]]:
        """Discover exact-listing public report links independently of the API."""
        curated = _CURATED_REPORTS.get(security.ticker)
        if not curated:
            return []
        listing_id = curated[0].split("_")[1]
        response = self.session.get(
            f"https://finance.yahoo.com/quote/{self._symbol(security.ticker)}/",
            timeout=min(self.timeout, 6),
        )
        response.raise_for_status()
        if len(response.text) > 8 * 1024 * 1024:
            raise ValueError("Yahoo 研究索引超过大小限制")
        ids = set(re.findall(rf"MS_{re.escape(listing_id)}_AnalystReport_\d{{13}}", response.text))
        rows = {report_id: dict(self._report_row(report_id, security)) for report_id in ids}
        # Public issuer pages may already contain report metadata. Preserve the
        # thumbnail only from the same JSON object as its exact report ID; never
        # borrow the first image on a page full of related reports.
        nodes: list[tuple[object, int]] = []
        for script in BeautifulSoup(response.text, "lxml").find_all("script"):
            try:
                nodes.append((json.loads(script.get_text()), 0))
            except ValueError:
                continue
        visited = 0
        while nodes and visited < 10000:
            node, depth = nodes.pop()
            visited += 1
            if depth > 12:
                continue
            if isinstance(node, dict):
                report_id = node.get("id") or node.get("reportId")
                if isinstance(report_id, str) and report_id in rows and node.get("snapshotUrl"):
                    url = str(node["snapshotUrl"])
                    if self._snapshot_matches(url, report_id):
                        rows[report_id]["snapshotUrl"] = url
                nodes.extend((item, depth + 1) for item in node.values())
            elif isinstance(node, list):
                nodes.extend((item, depth + 1) for item in node)
            elif isinstance(node, str) and node.lstrip().startswith(("{", "[")):
                try:
                    nodes.append((json.loads(node), depth + 1))
                except ValueError:
                    continue
        return list(rows.values())

    @staticmethod
    def _snapshot_matches(url: str, report_id: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != "s.yimg.com":
            return False
        listing_id = report_id.split("_")[1]
        image_id = re.fullmatch(rf"{re.escape(listing_id)}_(\d{{14}})\.jpg", parsed.path.rsplit("/", 1)[1])
        if not image_id:
            return False
        try:
            published = datetime.fromtimestamp(int(report_id.rsplit("_", 1)[1]) / 1000, tz=UTC).date()
            image_date = datetime.strptime(image_id[1], "%Y%m%d%H%M%S").date()
        except ValueError:
            return False
        return published - timedelta(days=1) <= image_date <= published

    @staticmethod
    def _report_row(report_id: str, security: MorningstarSecurity) -> Mapping[str, object]:
        return {"id": report_id, "reportDate": int(report_id.rsplit("_", 1)[1]),
            "provider": "Morningstar", "reportHeadline": f"Analyst Report: {security.company_name}"}

    @staticmethod
    def _symbol(ticker: str) -> str | None:
        if ticker.endswith(".HK"):
            # Yahoo 暂无这两只港股的同一上市口径 Morningstar 报告。腾讯 ADR
            # 也不能直接替代 0700.HK 的 HKD 公允价值。
            return None
        return "BRK-B" if ticker == "BRK.B" else ticker

    def _latest_report(
        self, security: MorningstarSecurity
    ) -> tuple[str, datetime, str, str | None]:
        symbol = self._symbol(security.ticker)
        if symbol is None:
            raise ValueError("Yahoo 无同一港股上市口径的 Morningstar 报告")
        reports: list[Mapping[str, object]] = []
        company_key = security.company_name.lower().split()[0]
        curated = _CURATED_REPORTS.get(security.ticker)
        if curated is not None:
            reports.append(
                {
                    "id": curated[0],
                    "reportDate": curated[1],
                    "provider": "Morningstar",
                    "reportHeadline": f"Analyst Report: {security.company_name}",
                    "snapshotUrl": (
                        f"https://s.yimg.com/uc/fin/img/ms-reports-thumbnails/{curated[2]}"
                    ),
                }
            )
        if hint := _REPORT_HINTS.get(security.ticker):
            reports.append(self._report_row(hint, security))
        discovery_error = None
        try:
            payload = self._search(
                {
                    "q": symbol,
                    "quotesCount": 3,
                    "newsCount": 0,
                    "listsCount": 0,
                    "enableFuzzyQuery": "false",
                    "enableNavLinks": "false",
                    "enableResearchReports": "true",
                    "researchReportsCount": 20,
                    "lang": "en-US",
                    "region": "US",
                }
            )
            reports.extend(
                row
                for row in payload.get("researchReports", [])
                if isinstance(row, Mapping)
                and row.get("provider") == "Morningstar"
                and "AnalystReport" in str(row.get("id") or "")
                and company_key in str(row.get("reportHeadline") or "").lower()
            )
        except (requests.RequestException, ValueError) as exc:
            discovery_error = str(exc)[:180]
            if not reports:
                raise
            logger.info(
                "morningstar.yahoo_discovery_fallback ticker=%s reason=%s",
                security.ticker,
                str(exc)[:180],
            )
        try:
            reports.extend(self._index_reports(security))
        except (requests.RequestException, ValueError) as exc:
            logger.info("morningstar.yahoo_index_failed ticker=%s reason=%s",
                security.ticker, str(exc)[:180])
        if not reports:
            raise ValueError("Yahoo 未返回 Morningstar 个股报告")
        listing_id = curated[0].split("_")[1] if curated else security.listing_id
        reports = [row for row in reports if re.fullmatch(
            rf"MS_{re.escape(listing_id or '')}_AnalystReport_\d{{13}}", str(row.get("id") or "")
        ) and str(row.get("reportDate")) == str(row["id"]).rsplit("_", 1)[1]]
        if not reports:
            raise ValueError("Yahoo 未返回同一上市标识及一致报告日期的个股报告")
        report = max(reports, key=lambda row: (int(row.get("reportDate") or 0), bool(row.get("snapshotUrl"))))
        headline = str(report.get("reportHeadline") or "")
        if company_key not in headline.lower():
            raise ValueError("Yahoo Morningstar 报告与标的公司不匹配")
        report_id = str(report["id"])
        if curated and report_id.split("_")[1] != curated[0].split("_")[1]:
            raise ValueError("Yahoo Morningstar 报告上市标识不匹配")
        report_ms = int(report.get("reportDate") or 0)
        if report_ms <= 0:
            raise ValueError("Yahoo Morningstar 报告缺发布日期")
        published = datetime.fromtimestamp(report_ms / 1000, tz=UTC)
        self.discovery_diagnostics[security.ticker] = {
            "newest_discovered_report": report_id,
            "report_published_at": published.isoformat(),
            "search_error": discovery_error,
        }
        return (
            report_id,
            published,
            _REPORT_URL.format(report_id=report_id),
            str(report.get("snapshotUrl") or "") or None,
        )

    def _snapshot_url(self, report_url: str) -> str:
        response = self.session.get(report_url, timeout=self.timeout)
        response.raise_for_status()
        matches = _SNAPSHOT_RE.findall(response.text)
        if not matches:
            raise ValueError("Yahoo Morningstar 报告缺首页快照")
        report_id = report_url.rstrip("/").rsplit("/", 1)[1]
        for raw in matches:
            snapshot_url = raw.rstrip("\\").replace(r"\/", "/")
            if self._snapshot_matches(snapshot_url, report_id):
                return snapshot_url
        raise ValueError("Yahoo Morningstar 报告快照上市标识或日期不匹配")

    @staticmethod
    def _value_crop(image: pyvips.Image) -> bytes:
        """只取报告首页的 Fair Value Estimate 栏，两次 OCR 共用同一张灰度图。"""
        left, right = (round(image.width * n / 612) for n in (105, 225))
        top, bottom = (round(image.height * n / 792) for n in (65, 145))
        if right <= left or bottom <= top:
            raise ValueError("Yahoo Morningstar 报告图像过小")
        crop = image.crop(left, top, right - left, bottom - top)
        if crop.hasalpha():
            crop = crop.extract_band(0, n=crop.bands - 1)
        gray = crop.colourspace("b-w")
        gray = gray.resize(960 / gray.width, vscale=640 / gray.height, kernel="cubic")
        return gray.linear(2.0, -round(gray.avg())).cast("uchar").pngsave_buffer()

    def _ocr_once(self, png: bytes, *, psm: int) -> tuple[float, str]:
        if not self.tesseract_path:
            raise ValueError("系统未安装 tesseract，无法读取 Yahoo 报告数值")
        result = subprocess.run(
            [
                self.tesseract_path,
                "stdin",
                "stdout",
                "--psm",
                str(psm),
                "-c",
                "tessedit_char_whitelist=0123456789.USDHK",
            ],
            input=png,
            check=True,
            capture_output=True,
            timeout=20,
        )
        match = _VALUE_RE.search(result.stdout.decode("utf-8"))
        if match is None:
            raise ValueError("Yahoo Morningstar 报告首页未识别出公允价值")
        value = float(match.group(1).replace(",", "."))
        currency = match.group(2).upper()
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Yahoo Morningstar 公允价值无效")
        return value, currency

    def _snapshot_image(self, url: str) -> pyvips.Image:
        """Bound external image decoding before OCR; never follow off-site redirects."""
        if not url.startswith("https://s.yimg.com/"):
            raise ValueError("Yahoo Morningstar 报告快照域名不合规")
        response = self.session.get(url, timeout=self.timeout, stream=True, allow_redirects=False)
        deadline = time.monotonic() + self.timeout
        chunks: list[bytes] = []
        total = 0
        try:
            response.raise_for_status()
            if 300 <= response.status_code < 400:
                raise ValueError("Yahoo report image redirect rejected")
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if time.monotonic() > deadline:
                    raise TimeoutError("Yahoo report image download exceeded deadline")
                total += len(chunk)
                if total > _MAX_SNAPSHOT_BYTES:
                    raise ValueError("Yahoo report image exceeds byte limit")
                chunks.append(chunk)
        finally:
            response.close()
        # 仅在估值工具需要 OCR 时加载 libvips。指定解码器，禁止自动识别其他文件类型。
        import pyvips

        data = b"".join(chunks)
        if data.startswith(b"\xff\xd8\xff"):
            loader = pyvips.Image.jpegload_buffer
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            loader = pyvips.Image.pngload_buffer
        elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            loader = pyvips.Image.webpload_buffer
        else:
            raise ValueError("Unsupported Yahoo report image")
        try:
            # libvips 先读头部，检查尺寸后才解码像素。
            image = loader(data, access="sequential", fail_on="error")
            if image.width * image.height > _MAX_SNAPSHOT_PIXELS:
                raise ValueError("Yahoo report image exceeds pixel limit")
            return image.copy_memory()
        except pyvips.Error as exc:
            raise ValueError("Invalid Yahoo report image") from exc

    def _read(
        self,
        security: MorningstarSecurity,
        *,
        checked_at: datetime,
    ) -> MorningstarFairValue:
        from src.valuation.morningstar import MorningstarFairValue

        report_id, published, report_url, curated_snapshot_url = self._latest_report(security)
        snapshot_url = curated_snapshot_url or self._snapshot_url(report_url)
        if not self._snapshot_matches(snapshot_url, report_id):
            raise ValueError("Yahoo Morningstar 快照与报告上市标识或日期不匹配")
        png = self._value_crop(self._snapshot_image(snapshot_url))
        first = self._ocr_once(png, psm=6)
        second = self._ocr_once(png, psm=11)
        if first != second:
            raise ValueError("Yahoo Morningstar 报告双重 OCR 结果不一致")
        value, currency = first
        if currency != security.currency:
            raise ValueError(f"Yahoo 报告币种 {currency} 与固定上市口径 {security.currency} 不符")
        return MorningstarFairValue(
            ticker=security.ticker,
            provider_code=security.provider_code,
            fair_value=value,
            currency=currency,
            rating_type="published-research",
            # 这是“最新报告再次确认该估值”的证据日期，不假定报告日一定改值。
            fair_value_updated_at=published.date().isoformat(),
            report_published_at=published.isoformat(),
            retrieved_at=checked_at.astimezone(UTC).isoformat(),
            source_provider="Morningstar report distributed by Yahoo Finance",
            source_url=report_url,
            observation_count=2,
            extraction_verified=True,
        )

    def fetch_all(
        self,
        securities: Mapping[str, MorningstarSecurity],
        *,
        checked_at: datetime,
    ) -> tuple[dict[str, MorningstarFairValue], dict[str, str]]:
        values: dict[str, MorningstarFairValue] = {}
        failures: dict[str, str] = {}
        for ticker, security in securities.items():
            try:
                values[ticker] = self._read(security, checked_at=checked_at)
            except Exception as exc:  # noqa: BLE001
                failures[ticker] = str(exc)[:240]
                logger.info(
                    "morningstar.yahoo_unavailable ticker=%s reason=%s",
                    ticker,
                    failures[ticker],
                )
        return values, failures
