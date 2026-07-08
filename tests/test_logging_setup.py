"""Tests for logging setup — file handler, format selection."""

import logging

from runpilot.config.schema import LoggingConfig
from runpilot.logging import setup_logging


def test_file_handler_created(tmp_path):
    log_file = tmp_path / "logs" / "app.log"
    cfg = LoggingConfig(file=str(log_file))
    setup_logging(cfg)
    root = logging.getLogger()
    file_handlers = [h for h in root.handlers if isinstance(h, logging.FileHandler)]
    assert len(file_handlers) >= 1
    assert log_file.parent.exists()


def test_no_file_handler_when_not_configured():
    cfg = LoggingConfig()
    setup_logging(cfg)
    root = logging.getLogger()
    file_handlers = [h for h in root.handlers if isinstance(h, logging.FileHandler)]
    assert len(file_handlers) == 0


def test_log_level_applied():
    cfg = LoggingConfig(level="WARNING")
    setup_logging(cfg)
    root = logging.getLogger()
    assert root.level == logging.WARNING
