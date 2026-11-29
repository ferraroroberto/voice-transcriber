"""`scripts/install_whisper_cpp.py` over an existing install: the files are replaced.

The real `main()` runs on a fake archive nested under `Release/`, as upstream's
is. Nothing reaches the network or runs a real binary.
"""

from __future__ import annotations

import importlib.util
import io
import logging
import subprocess
import zipfile
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = "whisper-bin-x64.zip"


@pytest.fixture
def mod() -> Any:
    spec = importlib.util.spec_from_file_location(
        "install_whisper_cpp_replace_under_test", REPO_ROOT / "scripts" / "install_whisper_cpp.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(root: Path, files: Dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _tree(root: Path) -> Dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file()}


def _force_install(mod: Any, monkeypatch: pytest.MonkeyPatch, vendor: Path, members: List[str]) -> int:
    """Run `--force` with a download that holds `members`, each reading "new"."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for member in members:
            zf.writestr(member, "new")

    def fake_urlopen(url: str, timeout: float = 0) -> io.BytesIO:
        response = io.BytesIO(buffer.getvalue())
        response.headers = {}
        return response

    monkeypatch.setattr(mod, "VENDOR_DIR", vendor)
    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(mod, "_pick_asset", lambda **_: {"name": ARCHIVE, "browser_download_url": "https://x"})
    monkeypatch.setattr(mod.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 0))
    monkeypatch.setattr(mod.sys, "argv", ["install_whisper_cpp.py", "--force"])
    return mod.main()


def test_force_replaces_an_existing_install(
    mod: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    vendor = tmp_path / "vendor"
    _write(vendor, {
        mod.BINARY_NAME: "old",
        "whisper.dll": "stub",
        "ggml-cuda.dll": "old",  # the other build's library, absent from this download
        "Release/whisper.dll": "stranded",  # left behind by an earlier run
        "models/ggml-large-v3-turbo.bin": "model",
        "notes.txt": "mine",
    })

    assert _force_install(
        mod, monkeypatch, vendor, [f"Release/{mod.BINARY_NAME}", "Release/whisper.dll"]
    ) == 0

    assert _tree(vendor) == {
        mod.BINARY_NAME: "new",
        "whisper.dll": "new",
        "models/ggml-large-v3-turbo.bin": "model",
        "notes.txt": "mine",
    }
    assert not (vendor / "Release").exists()


def test_a_download_without_a_server_leaves_the_install_alone(
    mod: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    vendor = tmp_path / "vendor"
    installed = {mod.BINARY_NAME: "old", "whisper.dll": "old"}
    _write(vendor, installed)

    with caplog.at_level(logging.ERROR):
        assert _force_install(mod, monkeypatch, vendor, ["Release/whisper.dll"]) == 1

    assert _tree(vendor) == installed
    assert "holds no" in caplog.text


def test_a_server_in_use_is_reported_and_nothing_is_replaced(
    mod: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    vendor = tmp_path / "vendor"
    installed = {mod.BINARY_NAME: "old", "ggml.dll": "old", "whisper.dll": "old"}
    _write(vendor, installed)
    unlink = Path.unlink

    def refuse_the_server(self: Path, missing_ok: bool = False) -> None:
        """What Windows does when asked to delete a running program."""
        if self == vendor / mod.BINARY_NAME:
            raise PermissionError(13, "Access is denied", str(self))
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse_the_server)

    with caplog.at_level(logging.ERROR):
        assert _force_install(
            mod, monkeypatch, vendor,
            [f"Release/{mod.BINARY_NAME}", "Release/ggml.dll", "Release/whisper.dll"],
        ) == 1

    assert _tree(vendor) == installed
    assert "Stop the whisper server" in caplog.text
