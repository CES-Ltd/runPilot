"""CLI entry point for RunPilot."""

from __future__ import annotations

import signal
import sys

import click
import structlog

from runpilot import __version__
from runpilot.config.schema import load_config
from runpilot.logging import setup_logging


@click.group()
@click.version_option(version=__version__, prog_name="runpilot")
def main() -> None:
    """RunPilot — edge-compute SCADA for smart factories."""


@main.command()
@click.argument("config_path", type=click.Path(exists=True))
def validate_config(config_path: str) -> None:
    """Validate a YAML config file and report errors."""
    try:
        cfg = load_config(config_path)
        click.echo(f"Config valid: {len(cfg.devices)} devices, "
                    f"{len(cfg.connectors)} connectors, "
                    f"{len(cfg.workflows)} workflows")
    except Exception as e:
        click.echo(f"Config error: {e}", err=True)
        sys.exit(1)


@main.command()
@click.option("--config", "-c", default="config/runpilot.yaml",
              type=click.Path(exists=True), help="Config file path")
def start(config: str) -> None:
    """Start all RunPilot services."""
    import asyncio

    cfg = load_config(config)
    setup_logging(cfg.logging)
    log = structlog.get_logger()
    log.info("runpilot.starting", version=__version__,
             devices=len(cfg.devices), connectors=len(cfg.connectors))

    async def _run() -> None:
        log.info("runpilot.started")
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
        log.info("runpilot.shutdown")

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        click.echo("Shutting down.")


@main.command()
def status() -> None:
    """Show RunPilot service status."""
    # ponytail: stub — real impl needs NATS health checks (Story 4)
    click.echo(f"RunPilot v{__version__} — status: not yet implemented")


if __name__ == "__main__":
    main()
