"""Structured logging setup using structlog."""

from __future__ import annotations

import logging
import sys

import structlog

from runpilot.config.schema import LoggingConfig


def setup_logging(cfg: LoggingConfig | None = None) -> None:
    """Configure structlog with JSON or console rendering."""
    if cfg is None:
        cfg = LoggingConfig()

    level = getattr(logging, cfg.level.value, logging.INFO)

    shared_processors: list = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
    ]

    if cfg.format == "json":
        renderer = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer()

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processor=renderer,
            foreign_pre_chain=shared_processors,
        )
    )

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)

    if cfg.file:
        from pathlib import Path
        Path(cfg.file).parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(cfg.file)
        fh.setFormatter(
            structlog.stdlib.ProcessorFormatter(
                processor=structlog.processors.JSONRenderer(),
                foreign_pre_chain=shared_processors,
            )
        )
        root.addHandler(fh)

    root.setLevel(level)
