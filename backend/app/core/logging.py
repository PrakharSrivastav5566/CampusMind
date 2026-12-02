"""Structured application logging without exposing secrets or document contents."""

import logging
import sys


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger for CampusMind services."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
        force=True,
    )


def get_logger(name: str) -> logging.Logger:
    """Return module logger."""
    return logging.getLogger(name)
