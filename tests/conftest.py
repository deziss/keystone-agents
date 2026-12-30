"""A Postgres database of its own for each test that asks for one. `KEYSTONE_TEST_DATABASE_URL` names a server whose
user may make databases; without it these tests are skipped."""

import os
import uuid
from collections.abc import Iterator
from urllib.parse import urlsplit, urlunsplit

import pytest


@pytest.fixture
def database() -> Iterator[str]:
    server = os.environ.get("KEYSTONE_TEST_DATABASE_URL")
    if not server:
        pytest.skip("KEYSTONE_TEST_DATABASE_URL names no Postgres server")
    import psycopg

    name = f"test_{uuid.uuid4().hex}"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
        yield urlunsplit(urlsplit(server)._replace(path=f"/{name}"))
        conn.execute(f"DROP DATABASE {name} WITH (FORCE)")
