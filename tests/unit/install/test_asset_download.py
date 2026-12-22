"""A broken download is refused before anything opens it.

Both fetch scripts run their real `main()` with the network faked: an empty or
corrupt whisper.cpp archive extracts nothing, and an empty model is neither
accepted nor kept, so the rerun the error asks for really fetches it again.
"""

from __future__ import annotations

import importlib.util
import io
import logging
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
ARCHIVE = "whisper-bin-x64.zip"
MODEL = "ggml-large-v3-turbo.bin"


def _script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", REPO_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("Release/whisper-server.exe", b"A" * 4096)
    return buffer.getvalue()


def _range_server(payload: bytes, *, honours_range: bool = True) -> Any:
    """A stand-in for `safe_outbound.fetch` that serves `payload` the way a release CDN does."""

    def fetch(url: str, *, headers: dict, timeout: float, max_body: int) -> SimpleNamespace:
        if not honours_range or not payload:
            return SimpleNamespace(status=200, headers={}, body=payload)
        first, last = headers["Range"].removeprefix("bytes=").split("-")
        body = payload[int(first):int(last) + 1]
        assert len(body) <= max_body
        content_range = f"bytes {first}-{int(first) + len(body) - 1}/{len(payload)}"
        return SimpleNamespace(status=206, headers={"content-range": content_range}, body=body)

    return fetch


def _bad_member() -> bytes:
    """A zip that opens and lists fine but whose one file fails its CRC."""
    return _zip_bytes().replace(b"A" * 4096, b"B" + b"A" * 4095)


@pytest.mark.parametrize(
    ("payload", "says"),
    [
        pytest.param(b"", "empty", id="empty"),
        pytest.param(_zip_bytes()[:200], "corrupt", id="truncated"),
        pytest.param(_bad_member(), "corrupt", id="bad-crc"),
        pytest.param(b"<html>rate limited</html>", "corrupt", id="not-a-zip"),
    ],
)
def test_broken_archive_is_refused_before_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    payload: bytes, says: str,
) -> None:
    mod = _script("install_whisper_cpp")
    vendor = tmp_path / "vendor"

    monkeypatch.setattr(mod, "VENDOR_DIR", vendor)
    monkeypatch.setattr(mod, "fetch", _range_server(payload))
    monkeypatch.setattr(mod, "_pick_asset", lambda **_: {"name": ARCHIVE, "browser_download_url": "https://x"})
    monkeypatch.setattr(mod.sys, "argv", ["install_whisper_cpp.py"])

    with caplog.at_level(logging.INFO):
        assert mod.main() == 1

    assert list(vendor.rglob("*")) == []
    error = next(r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)
    assert ARCHIVE in error and says in error and "rerun setup" in error


def _fake_hf(monkeypatch: pytest.MonkeyPatch, payload: bytes) -> List[bool]:
    """Stand in for `huggingface_hub`; returns each call's `force_download`."""
    forced: List[bool] = []

    def download(repo_id: str, filename: str, local_dir: str, force_download: bool = False) -> str:
        forced.append(force_download)
        target = Path(local_dir) / filename
        target.write_bytes(payload)
        return str(target)

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(hf_hub_download=download))
    return forced


def test_empty_model_download_is_refused_and_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    mod = _script("download_model")
    _fake_hf(monkeypatch, b"")
    monkeypatch.setattr(mod.sys, "argv", ["download_model.py", "--dest", str(tmp_path)])

    assert mod.main() == 1

    assert not (tmp_path / MODEL).exists()
    error = next(r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)
    assert MODEL in error and "empty" in error and "rerun setup" in error


def test_empty_model_left_on_disk_is_downloaded_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _script("download_model")
    forced = _fake_hf(monkeypatch, b"weights")
    (tmp_path / MODEL).write_bytes(b"")
    monkeypatch.setattr(mod.sys, "argv", ["download_model.py", "--dest", str(tmp_path)])

    assert mod.main() == 0

    assert forced == [True]
    assert (tmp_path / MODEL).read_bytes() == b"weights"


@pytest.mark.parametrize("honours_range", [True, False])
def test_download_reassembles_the_archive_from_range_pieces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, honours_range: bool,
) -> None:
    mod = _script("install_whisper_cpp")
    payload = _zip_bytes()
    monkeypatch.setattr(mod, "DOWNLOAD_CHUNK", 1000)
    monkeypatch.setattr(mod, "fetch", _range_server(payload, honours_range=honours_range))
    if not honours_range:
        monkeypatch.setattr(mod, "DOWNLOAD_CHUNK", len(payload))

    dest = tmp_path / ARCHIVE
    mod._download("https://example.invalid/asset.zip", dest)

    assert dest.read_bytes() == payload


def test_download_refuses_a_server_that_answers_a_range_with_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _script("install_whisper_cpp")
    monkeypatch.setattr(
        mod, "fetch", lambda *a, **k: SimpleNamespace(status=403, headers={}, body=b"denied"),
    )

    with pytest.raises(RuntimeError, match="403"):
        mod._download("https://example.invalid/asset.zip", tmp_path / ARCHIVE)


def test_download_goes_through_the_outbound_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.safe_outbound import fetch

    assert _script("install_whisper_cpp").fetch is fetch
