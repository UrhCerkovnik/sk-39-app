"""Test fixtures: a throw-away PostgreSQL (via the `pgserver` pip package) and fakeredis.

Run from the repo root:  python3 -m pytest vagrant/app/tests
Tests are skipped if pgserver is not installed (production uses apt packages only).
"""
import pathlib
import re
import sys
import tempfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

pgserver = pytest.importorskip("pgserver")
fakeredis = pytest.importorskip("fakeredis")
import psycopg2  # noqa: E402

from notes.app import create_app  # noqa: E402

SCHEMA = (pathlib.Path(__file__).resolve().parents[1] / "schema.sql").read_text()


@pytest.fixture(scope="session")
def pg_uri():
    server = pgserver.get_server(tempfile.mkdtemp(), cleanup_mode="stop")
    uri = server.get_uri()
    with psycopg2.connect(uri) as conn, conn.cursor() as cur:
        cur.execute(SCHEMA)
    yield uri
    server.cleanup()


@pytest.fixture
def app(pg_uri):
    with psycopg2.connect(pg_uri) as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE users, notes RESTART IDENTITY CASCADE")
    return create_app({
        "TESTING": True,
        "SECRET_KEY": "test",
        "DATABASE_URL": pg_uri,
        "SESSION_COOKIE_SECURE": False,
        "REDIS_CLIENT": fakeredis.FakeRedis(decode_responses=True),
    })


@pytest.fixture
def client(app):
    return app.test_client()


def csrf(client, path):
    """GET a page and extract the CSRF token from its form."""
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
