"""A PostgreSQL server for the tests, which starts and stops with them.

It has its own data directory and no network port, so the tests never reach
another server of the computer.
"""

import os
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from mekoria_core import Store, create_store

CELL = "0193d5a0-0000-7000-8000-000000000001"
OWNER = "owner"
APP = "app"
READER = "reader"
OTHER = "other"
"""A role that has no permission until a test gives it one."""


def program(name: str) -> str:
    """Return the path of a program of PostgreSQL, the newest one of Debian's."""
    found = shutil.which(name)
    debian = Path("/usr/lib/postgresql").glob(f"*/bin/{name}")
    newest = sorted(debian, key=lambda path: int(path.parts[4]), reverse=True)
    if found or newest:
        return found or str(newest[0])
    pytest.exit(f"the tests need PostgreSQL, and there is no {name}", returncode=1)


@pytest.fixture(scope="session")
def server() -> Iterator[str]:
    """The directory of the socket of a new server."""
    for name in list(os.environ):
        if name.startswith("PG"):
            del os.environ[name]
    # The path of a socket can have about 100 bytes, so it is not pytest's one.
    with TemporaryDirectory(prefix="mekoria-") as directory:
        data = Path(directory) / "data"
        environment = {**os.environ, "LC_ALL": "C"}
        subprocess.run(
            [program("initdb"), "--no-sync", "--auth=trust", "--encoding=UTF8"]
            + ["--no-locale", f"--username={OWNER}", data],
            check=True,
            env=environment,
            stdout=subprocess.DEVNULL,
        )
        settings = {
            "listen_addresses": "",
            "unix_socket_directories": directory,
            "fsync": "off",
            "shared_buffers": "16MB",
            "log_min_messages": "fatal",
            "log_min_error_statement": "panic",
        }
        options = [f"--{name}={value}" for name, value in settings.items()]
        process = subprocess.Popen(
            [program("postgres"), "-D", data, *options], env=environment
        )
        try:
            wait_for(directory, process)
            with psycopg.connect(conninfo(directory), autocommit=True) as connection:
                connection.execute(f"CREATE ROLE {APP} LOGIN")
                connection.execute(f"CREATE ROLE {READER} LOGIN")
                connection.execute(f"CREATE ROLE {OTHER} LOGIN")
                connection.execute("CREATE DATABASE prepared")
            create_store(
                conninfo(directory, "prepared"),
                app_role=APP,
                reader_role=READER,
                cell_id=CELL,
            )
            yield directory
        finally:
            # A fast shutdown, which does not wait for connections that are open.
            process.send_signal(signal.SIGINT)
            process.wait()


def wait_for(directory: str, process: subprocess.Popen) -> None:
    for _ in range(300):
        try:
            psycopg.connect(conninfo(directory)).close()
            return
        except psycopg.OperationalError:
            assert process.poll() is None, "the server ended"
            time.sleep(0.1)
    raise TimeoutError("the server did not start in 30 seconds")


def conninfo(server: str, dbname: str = "postgres", user: str = OWNER) -> str:
    return make_conninfo(host=server, dbname=dbname, user=user)


_numbers = count()


@pytest.fixture
def new_database(server: str) -> Callable[[str], str]:
    """Make a database, as a copy of a template, and return its name."""

    def make(options: str = "TEMPLATE template0") -> str:
        name = f"test_{next(_numbers)}"
        with psycopg.connect(conninfo(server), autocommit=True) as connection:
            connection.execute(f"CREATE DATABASE {name} {options}")
        return name

    return make


@pytest.fixture
def database(new_database: Callable[[str], str]) -> str:
    """The name of a database with an empty store."""
    return new_database("TEMPLATE prepared")


@pytest.fixture
def app(server: str, database: str) -> str:
    """What a store connects to the database with."""
    return conninfo(server, database, APP)


@pytest.fixture
def owner(server: str, database: str) -> Iterator[psycopg.Connection]:
    """A connection of the role that owns the tables."""
    with psycopg.connect(conninfo(server, database), autocommit=True) as connection:
        yield connection


@pytest.fixture
def store(app: str) -> Iterator[Store]:
    with Store(app) as store:
        yield store
