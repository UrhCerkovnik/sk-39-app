"""Functional tests for the Notes application."""
from conftest import csrf


def register(client, user="alice", pw="correct-horse"):
    return client.post("/register", data={"username": user, "password": pw,
                                          "csrf": csrf(client, "/register")})


def login(client, user="alice", pw="correct-horse"):
    return client.post("/login", data={"username": user, "password": pw,
                                       "csrf": csrf(client, "/login")})


def test_index_requires_login(client):
    assert client.get("/").headers["Location"].endswith("/login")


def test_register_login_and_notes(client, app):
    assert register(client).status_code == 302
    assert login(client).headers["Location"].endswith("/")
    token = csrf(client, "/")
    client.post("/notes", data={"body": "buy milk", "csrf": token})
    assert "buy milk" in client.get("/").get_data(as_text=True)
    # The list is now cached in Redis
    assert app.extensions["redis"].get("notes:user:1") is not None


def test_password_is_hashed(client, pg_uri):
    import psycopg2
    register(client)
    with psycopg2.connect(pg_uri) as conn, conn.cursor() as cur:
        cur.execute("SELECT password_hash FROM users")
        stored = cur.fetchone()[0]
    assert "correct-horse" not in stored and stored.startswith(("scrypt:", "pbkdf2:"))


def test_duplicate_and_weak_registration(client):
    register(client)
    assert "taken" in register(client).get_data(as_text=True)
    resp = client.post("/register", data={"username": "bob", "password": "short",
                                          "csrf": csrf(client, "/register")})
    assert "at least 8" in resp.get_data(as_text=True)


def test_csrf_required(client):
    assert client.post("/login", data={"username": "x", "password": "y"}).status_code == 400


def test_cannot_delete_other_users_note(app):
    a, b = app.test_client(), app.test_client()
    register(a, "alice"); login(a, "alice")
    a.post("/notes", data={"body": "secret", "csrf": csrf(a, "/")})
    register(b, "bob"); login(b, "bob")
    assert b.post("/notes/1/delete", data={"csrf": csrf(b, "/")}).status_code == 404
    assert "secret" in a.get("/").get_data(as_text=True)


def test_login_rate_limit(client):
    register(client)
    for _ in range(5):
        login(client, pw="wrong-password")
    assert login(client).status_code == 429


def test_healthz_and_metrics(client):
    assert client.get("/healthz").get_json()["status"] == "ok"
    client.get("/login")
    assert b"notes_http_requests_total" in client.get("/metrics").data
