"""Bundled ThermoLib runtime assets for the chemical module."""

from pathlib import Path

ROOT = Path(__file__).resolve()
ASSETS = ROOT / "assets"
BIN = ASSETS / "bin"
PROPERTIES = ASSETS / "properties"

__all__ = ["ROOT", "ASSETS", "BIN", "PROPERTIES"]
