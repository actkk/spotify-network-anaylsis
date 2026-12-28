from __future__ import annotations

import logging
from typing import Optional

from rich.console import Console
from rich.logging import RichHandler


# One shared console, so log lines and the progress bar do not overwrite each other.
console = Console(stderr=True)


def configure_logging(level: int = logging.INFO) -> None:
    """Configure Rich logging once per process."""
    if logging.getLogger().handlers:
        return

    handler = RichHandler(console=console, rich_tracebacks=True, markup=False, show_path=False)
    logging.basicConfig(
        level=level,
        format="%(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[handler],
    )


def get_logger(name: Optional[str] = None) -> logging.Logger:
    configure_logging()
    return logging.getLogger(name)


__all__ = ["configure_logging", "get_logger", "console"]
