"""Embodied Agent CLI."""

from __future__ import annotations

import click


@click.group()
def cli() -> None:
    """Embodied Intelligence Agent CLI."""


@cli.group()
def speech() -> None:
    """Speech subsystem commands."""


@speech.command(name="pc")
def run_pc() -> None:
    """Run the PC speech service."""
    from embodied_agent.speech.pc_service import run_pc_service

    run_pc_service()


@speech.command(name="eai-bridge")
def run_bridge() -> None:
    """Run the EAI_BOX audio bridge."""
    from embodied_agent.speech.eai_bridge import run_eai_bridge

    run_eai_bridge()


if __name__ == "__main__":
    cli()
