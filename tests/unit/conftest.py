"""Shared monitor doubles."""

import time
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def bm():
    """A monitor double whose waits run on the wall clock."""
    return MagicMock(clock=time)
