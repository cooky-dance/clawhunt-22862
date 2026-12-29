import os
import signal
import sys

import pytest

APP_DIR = os.environ.get("APP_DIR", "/app")
sys.path.append(APP_DIR)


@pytest.fixture(autouse=True)
def _deadline():
    """A hung call must fail its own test, not the whole suite."""
    def expire(signum, frame):
        raise AssertionError("test exceeded its time limit (deadlock or hang?)")
    previous = signal.signal(signal.SIGALRM, expire)
    signal.alarm(90)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)
