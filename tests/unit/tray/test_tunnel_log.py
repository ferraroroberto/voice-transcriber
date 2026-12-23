"""The tunnel log is size-rotated and keeps a few files, however long it runs."""

from __future__ import annotations

import io
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from src.web import tunnel


def _handler(sink: logging.Logger) -> RotatingFileHandler:
    (handler,) = sink.handlers
    assert isinstance(handler, RotatingFileHandler)
    return handler


def test_default_rotation_setting(tmp_path: Path) -> None:
    sink = tunnel.open_rotating_log(tmp_path / "cloudflared.log")
    handler = _handler(sink)
    assert handler.maxBytes == tunnel.LOG_MAX_BYTES == 1024 * 1024
    assert handler.backupCount == tunnel.LOG_BACKUP_COUNT == 3
    handler.close()


def test_pumped_output_rotates_and_keeps_only_the_backups(tmp_path: Path) -> None:
    log = tmp_path / "cloudflared.log"
    sink = tunnel.open_rotating_log(log, max_bytes=200, backup_count=2)
    lines = [f"line {n:03d} " + "x" * 40 for n in range(60)]
    tunnel.pump_output(io.StringIO("\n".join(lines) + "\n"), sink)

    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["cloudflared.log", "cloudflared.log.1", "cloudflared.log.2"]
    assert all(p.stat().st_size <= 200 for p in tmp_path.iterdir())
    assert "line 059" in log.read_text(encoding="utf-8")
    assert sink.handlers == []  # closed at EOF


def test_log_lines_do_not_reach_the_app_log(tmp_path: Path, caplog) -> None:
    sink = tunnel.open_rotating_log(tmp_path / "cloudflared.log")
    with caplog.at_level(logging.INFO):
        tunnel.pump_output(io.StringIO("connection registered\n"), sink)
    assert "connection registered" not in caplog.text
