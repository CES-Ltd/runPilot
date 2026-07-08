"""CLI entry point for RunPilot."""

from __future__ import annotations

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
        from runpilot.workflow.transforms import TRANSFORM_REGISTRY

        unknown = sorted({
            t.type for w in cfg.workflows for t in w.transforms
        } - set(TRANSFORM_REGISTRY))
        if unknown:
            raise ValueError(f"Unknown transform types: {', '.join(unknown)}")
        click.echo(f"Config valid: {len(cfg.devices)} devices, "
                    f"{len(cfg.connectors)} connectors, "
                    f"{len(cfg.workflows)} workflows")
    except Exception as e:
        click.echo(f"Config error: {e}", err=True)
        sys.exit(1)


@main.command()
@click.option("--config", "-c", default="config/runpilot.yaml",
              type=click.Path(exists=True), help="Config file path")
@click.option("--api-host", default="0.0.0.0", show_default=True,
              help="API bind address")
@click.option("--api-port", default=8080, show_default=True, type=int,
              help="API port")
def start(config: str, api_host: str, api_port: int) -> None:
    """Start all RunPilot services."""
    import asyncio

    cfg = load_config(config)
    setup_logging(cfg.logging)
    log = structlog.get_logger()
    log.info("runpilot.starting", version=__version__,
             devices=len(cfg.devices), connectors=len(cfg.connectors))

    from runpilot.runtime import run

    try:
        asyncio.run(run(cfg, api_host=api_host, api_port=api_port))
    except KeyboardInterrupt:
        click.echo("Shutting down.")


@main.command()
def status() -> None:
    """Show RunPilot service status."""
    # ponytail: stub — real impl needs NATS health checks (Story 4)
    click.echo(f"RunPilot v{__version__} — status: not yet implemented")


if __name__ == "__main__":
    main()
