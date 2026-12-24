"""A test fails if the code it runs uses the network.

The package opens no connection itself. `mekoria.sdk.mail` uses one that the caller
opened, and its tests give it one that has no socket.

Python reports each network socket it makes and each name lookup to an audit
hook, so an attempt counts even if the code ignores the error. An attempt while
pytest imports the tests, or in a thread that outlives its test, fails the next
test to end. A hook does not see native code or other processes. For those, CI
runs the installed package under strace, with
.github/scripts/check-no-network.sh.
"""

import platform
import sys

import pytest

_attempts = []

# pytest-xdist asks for the platform. For the answer, Python on Windows gets the name
# of the computer from the module socket. It does so once, and keeps the answer.
platform.uname()


def _refuse_sockets(event, arguments):
    if event.startswith("socket."):
        _attempts.append(f"{event} {arguments}")
        raise RuntimeError(f"a test used the network: {event}")


sys.addaudithook(_refuse_sockets)


@pytest.fixture(autouse=True)
def no_network():
    yield
    attempts = _attempts.copy()
    _attempts.clear()
    assert not attempts, "the test used the network"
