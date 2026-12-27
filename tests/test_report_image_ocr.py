"""Exercise real decoders and the report crop without downloading reports or requiring OCR."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import pyvips

from src.valuation.morningstar import SECURITIES
from src.valuation.yahoo_morningstar import _CURATED_REPORTS, YahooMorningstarProvider


def _provider(data):
    response = Mock(status_code=200)
    response.iter_content.return_value = [data[:12], data[12:]]
    session = SimpleNamespace(headers={}, get=Mock(return_value=response))
    return YahooMorningstarProvider(session=session, tesseract_path="tesseract")


def _report(extension):
    # A dark rectangle in the middle of the value cell, a second one outside it.
    image = pyvips.Image.black(612, 792, bands=3).invert()
    for x in (155, 450):
        image = image.draw_rect([0, 0, 0], x, 95, 20, 20, fill=True)
    return image.write_to_buffer(extension)


@pytest.mark.parametrize("extension", [".png", ".webp", ".jpg"])
def test_snapshot_crop_and_two_pass_confirmation(monkeypatch, extension):
    provider = _provider(_report(extension))
    report, stamp, filename = _CURATED_REPORTS["MSFT"]
    published = datetime.fromtimestamp(stamp / 1000, tz=UTC)
    snapshot = "https://s.yimg.com/" + filename
    monkeypatch.setattr(provider, "_latest_report", lambda _: (
        report, published, "https://finance.yahoo.com/research/reports/" + report + "/", snapshot,
    ))
    ocr = Mock(return_value=SimpleNamespace(stdout=b"600.00 USD\n"))
    monkeypatch.setattr("src.valuation.yahoo_morningstar.subprocess.run", ocr)
    value = provider._read(SECURITIES["MSFT"], checked_at=published)
    assert value.fair_value == 600 and value.currency == "USD"
    assert value.extraction_verified and value.observation_count == 2
    assert [call.args[0][1:5] for call in ocr.call_args_list] == [
        ["stdin", "stdout", "--psm", "6"], ["stdin", "stdout", "--psm", "11"],
    ]
    first, second = ocr.call_args_list
    assert first.kwargs["input"] == second.kwargs["input"]
    gray = pyvips.Image.pngload_buffer(first.kwargs["input"])
    assert (gray.width, gray.height, gray.bands) == (960, 640, 1)
    assert gray(480, 320)[0] < 20 and gray(100, 100)[0] > 230
    assert 240 < gray.avg() < 249


@pytest.mark.parametrize("data", [b"II*\x00", b"GIF89a", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"RIFFxxxxWEBP"])
def test_snapshot_rejects_unsupported_or_broken_images(data):
    with pytest.raises(ValueError):
        _provider(data)._snapshot_image("https://s.yimg.com/report.jpg")


@pytest.mark.parametrize("second", [(601, "USD"), (600, "HKD")])
def test_disagreeing_ocr_results_cannot_publish(monkeypatch, second):
    provider = _provider(_report(".png"))
    report, stamp, filename = _CURATED_REPORTS["MSFT"]
    published = datetime.fromtimestamp(stamp / 1000, tz=UTC)
    monkeypatch.setattr(provider, "_latest_report", lambda _: (
        report, published, "https://finance.yahoo.com/research/reports/" + report + "/",
        "https://s.yimg.com/" + filename,
    ))
    monkeypatch.setattr(provider, "_ocr_once", Mock(side_effect=[(600, "USD"), second]))
    with pytest.raises(ValueError, match="双重 OCR 结果不一致"):
        provider._read(SECURITIES["MSFT"], checked_at=published)
