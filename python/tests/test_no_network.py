"""The check in conftest.py that no test uses the network."""

from pathlib import Path

pytest_plugins = ["pytester"]

# Each of the first two tests hides the error, as a library can.
TESTS = """
import socket
import pytest

def test_a_socket():
    with pytest.raises(RuntimeError):
        socket.socket()

def test_a_name_lookup():
    with pytest.raises(RuntimeError):
        socket.getaddrinfo("example.invalid", 443)

def test_neither():
    pass
"""


def test_a_hidden_use_of_the_network_is_refused_and_fails_its_test(pytester):
    conftest = Path(__file__).with_name("conftest.py")
    pytester.makeconftest(conftest.read_text("utf-8"))
    pytester.makepyfile(TESTS)
    result = pytester.runpytest_subprocess()
    # All three pass, and then the check gives an error for the first two.
    result.assert_outcomes(passed=3, errors=2)
    result.stdout.fnmatch_lines(["ERROR *::test_a_socket*", "ERROR *::test_a_name_*"])
