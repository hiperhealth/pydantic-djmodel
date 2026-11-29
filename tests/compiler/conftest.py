"""Run the compiler suite on its supported dependency versions."""

import sys

from pathlib import Path

import pydantic
import pytest


def pytest_ignore_collect(
    collection_path: Path, config: pytest.Config
) -> bool | None:
    """Leave the native registry tests enabled on older versions."""
    pydantic_version = tuple(
        int(part) for part in pydantic.__version__.split('.')[:2]
    )
    if sys.version_info < (3, 11) or pydantic_version < (2, 11):
        return True
    return None
