"""Jarvis version information."""

from __future__ import annotations

from pathlib import Path

__version__ = "3.5.0"
VERSION_NAME = "Jarvis 3.5"


def version_file(base_dir: Path | None = None) -> str:
    """Read the root ``VERSION`` file, falling back to the bundled constant."""
    if base_dir is not None:
        try:
            value = (Path(base_dir) / "VERSION").read_text(encoding="utf-8").strip()
            if value:
                return value
        except OSError:
            pass
    return __version__
