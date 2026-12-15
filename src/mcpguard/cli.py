"""Command line entry point: `mcpguard run -- <server command> [args...]`."""

from __future__ import annotations

import asyncio
import logging
import sys

import typer

from . import __version__
from .proxy import run_proxy

app = typer.Typer(add_completion=False, no_args_is_help=True)


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        stream=sys.stderr,  # stdout belongs to the protocol
        level=level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _event_loop_runner():
    try:
        import uvloop  # faster event loop on macOS/Linux

        return uvloop.run
    except ImportError:
        return asyncio.run


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def run(
    ctx: typer.Context,
    name: str = typer.Option("upstream", help="Name of the wrapped server (used in logs)."),
    log_level: str = typer.Option("info", help="debug | info | warning | error"),
    timeout: float = typer.Option(60.0, help="Seconds to wait for each reply from the server."),
) -> None:
    """Wrap one MCP server: mcpguard run -- npx -y @modelcontextprotocol/server-everything"""
    command = ctx.args
    if not command:
        typer.echo("error: give the server command after --", err=True)
        raise typer.Exit(2)
    _setup_logging(log_level)
    code = _event_loop_runner()(run_proxy(command, name=name, timeout=timeout))
    raise typer.Exit(code)


@app.command()
def version() -> None:
    """Print the version."""
    typer.echo(__version__)


if __name__ == "__main__":
    app()
