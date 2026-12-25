"""Notes - a small multi-user notes web app (Flask).

It uses three other components of the stack:
  * PostgreSQL - stores users and notes
  * Redis      - caches each user's note list, counts failed logins
  * Prometheus - reads the /metrics page of this app

Settings come from environment variables (in Docker: the compose ".env" file):
  SECRET_KEY            secret used to sign the session cookie (required)
  DATABASE_URL          e.g. postgresql://notes:password@db:5432/notes
  REDIS_URL             e.g. redis://:password@redis:6379/0
  SESSION_COOKIE_SECURE "true" (default) sends the session cookie only over HTTPS
  INIT_DB               "true" (default) creates the tables from schema.sql at start

gunicorn starts it with:  gunicorn "notes.app:create_app()"
"""
import json
import logging
import pathlib
import os
import re
import secrets
from functools import wraps

import psycopg2
import redis
from flask import (Flask, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

log = logging.getLogger("notes")

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")   # allowed usernames
MAX_NOTE_LEN = 2000
CACHE_SECONDS = 60          # how long a cached note list stays in Redis
MAX_FAILED_LOGINS = 5       # failed logins per IP address ...
LOCKOUT_SECONDS = 15 * 60   # ... then this IP is blocked for 15 minutes

# Prometheus metrics (counters only go up; Prometheus calculates rates from them).
REQUESTS = Counter("notes_http_requests_total", "HTTP requests", ["method", "endpoint", "status"])
LOGINS = Counter("notes_logins_total", "Login attempts", ["result"])


def create_app(test_config=None):
    """Create and configure the Flask app."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        DATABASE_URL=os.environ.get("DATABASE_URL", "postgresql://notes@db:5432/notes"),
        REDIS_URL=os.environ.get("REDIS_URL", "redis://redis:6379/0"),
        # send the cookie only over HTTPS (nginx terminates TLS in front of the app)
        SESSION_COOKIE_SECURE=env_flag("SESSION_COOKIE_SECURE", True),
        SESSION_COOKIE_HTTPONLY=True,    # JavaScript can not read the cookie
        SESSION_COOKIE_SAMESITE="Lax",   # browser does not send it with cross-site POSTs
    )
    if test_config:
        app.config.update(test_config)
    if not app.config["SECRET_KEY"]:
        raise RuntimeError("SECRET_KEY is not set")

    # nginx is in front of the app. ProxyFix reads the X-Forwarded-For/-Proto headers
    # that nginx sets, so request.remote_addr is the real client IP (not 127.0.0.1).
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    # One Redis client for the whole app (tests pass in a fake one).
    app.extensions["redis"] = app.config.get("REDIS_CLIENT") or redis.Redis.from_url(
        app.config["REDIS_URL"], socket_timeout=2, decode_responses=True)

    app.jinja_env.globals["csrf_token"] = csrf_token
    app.before_request(check_csrf)
    app.after_request(count_request)
    app.teardown_appcontext(close_db)
    register_routes(app)
    if env_flag("INIT_DB", True) and not app.config.get("TESTING"):
        init_db(app)
    return app


def env_flag(name, default):
    """Read a true/false environment variable ("1", "true", "yes" = true)."""
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in ("1", "true", "yes")


def init_db(app):
    """Create the tables from schema.sql (safe to run again: it uses IF NOT EXISTS)."""
    schema = (pathlib.Path(__file__).resolve().parent.parent / "schema.sql").read_text()
    conn = psycopg2.connect(app.config["DATABASE_URL"])
    try:
        with conn, conn.cursor() as cur:
            # several gunicorn workers start at the same time: the lock lets only one
            # of them create the tables, the others wait and then find them already there
            cur.execute("SELECT pg_advisory_xact_lock(39)")
            cur.execute(schema)
    finally:
        conn.close()


# --- Database and cache --------------------------------------------------------
def get_db():
    """Open one PostgreSQL connection per request (closed again in close_db)."""
    if "db" not in g:
        g.db = psycopg2.connect(current_app.config["DATABASE_URL"])
    return g.db


def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def get_redis():
    return current_app.extensions["redis"]


def load_notes(user_id):
    """Return the user's notes: from the Redis cache if there, else from PostgreSQL."""
    key = f"notes:user:{user_id}"
    try:
        cached = get_redis().get(key)
        if cached is not None:
            return json.loads(cached)
    except redis.RedisError:
        pass                    # the cache is optional: if Redis is down, use the DB
    with get_db().cursor() as cur:
        # %s placeholders: psycopg2 escapes the values -> no SQL injection.
        cur.execute("SELECT id, body, to_char(created_at, 'YYYY-MM-DD HH24:MI') "
                    "FROM notes WHERE user_id = %s ORDER BY id DESC", (user_id,))
        notes = [{"id": i, "body": b, "created": c} for i, b, c in cur.fetchall()]
    try:
        get_redis().setex(key, CACHE_SECONDS, json.dumps(notes))
    except redis.RedisError:
        pass
    return notes


def forget_notes(user_id):
    """Delete the cached list after a change, so the next page load reads the DB."""
    try:
        get_redis().delete(f"notes:user:{user_id}")
    except redis.RedisError:
        pass


# --- Security helpers ----------------------------------------------------------
def login_required(view):
    """Decorator: only logged-in users can open the page, others go to /login."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def csrf_token():
    """Random token stored in the session and put into every form."""
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def check_csrf():
    """Every POST must send back the token from the form (protects against CSRF)."""
    if request.method == "POST":
        sent = request.form.get("csrf", "")
        if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
            abort(400, "Invalid CSRF token")


def count_request(response):
    """Count every request for Prometheus (except Prometheus' own /metrics calls)."""
    if request.endpoint != "metrics":
        REQUESTS.labels(request.method, request.endpoint or "unknown", response.status_code).inc()
    return response


def failed_logins(ip):
    try:
        return int(get_redis().get(f"login_fail:{ip}") or 0)
    except redis.RedisError:
        return 0


def add_failed_login(ip):
    """Count a failed login in Redis; the counter disappears after LOCKOUT_SECONDS."""
    try:
        get_redis().incr(f"login_fail:{ip}")
        get_redis().expire(f"login_fail:{ip}", LOCKOUT_SECONDS)
    except redis.RedisError:
        pass


# --- Pages ---------------------------------------------------------------------
def register_routes(app):

    @app.get("/")
    @login_required
    def index():
        return render_template("index.html", notes=load_notes(session["user_id"]))

    @app.post("/notes")
    @login_required
    def add_note():
        body = request.form.get("body", "").strip()
        if not body or len(body) > MAX_NOTE_LEN:
            flash(f"A note must have 1-{MAX_NOTE_LEN} characters.")
            return redirect(url_for("index"))
        db = get_db()
        with db.cursor() as cur:
            cur.execute("INSERT INTO notes (user_id, body) VALUES (%s, %s)",
                        (session["user_id"], body))
        db.commit()
        forget_notes(session["user_id"])
        return redirect(url_for("index"))

    @app.post("/notes/<int:note_id>/delete")
    @login_required
    def delete_note(note_id):
        db = get_db()
        with db.cursor() as cur:
            # "AND user_id = ..." : you can only delete your own notes.
            cur.execute("DELETE FROM notes WHERE id = %s AND user_id = %s",
                        (note_id, session["user_id"]))
            deleted = cur.rowcount
        db.commit()
        if not deleted:
            abort(404)
        forget_notes(session["user_id"])
        return redirect(url_for("index"))

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            if not USERNAME_RE.match(username):
                flash("Username: 3-32 characters, letters, digits, _ . -")
            elif len(password) < 8:
                flash("Password must have at least 8 characters.")
            else:
                db = get_db()
                with db.cursor() as cur:
                    # Only a salted hash of the password is stored, never the password.
                    cur.execute("INSERT INTO users (username, password_hash) VALUES (%s, %s) "
                                "ON CONFLICT (username) DO NOTHING",
                                (username, generate_password_hash(password)))
                    created = cur.rowcount
                db.commit()
                if created:
                    log.info("new user registered: %s", username)
                    flash("Account created, please log in.")
                    return redirect(url_for("login"))
                flash("That username is taken.")
        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            ip = request.remote_addr
            if failed_logins(ip) >= MAX_FAILED_LOGINS:
                LOGINS.labels("blocked").inc()
                return render_template("login.html",
                                       error="Too many failed logins, try again later."), 429
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            with get_db().cursor() as cur:
                cur.execute("SELECT id, password_hash FROM users WHERE username = %s", (username,))
                row = cur.fetchone()
            if row and check_password_hash(row[1], password):
                session.clear()          # start a fresh session after login
                session["user_id"], session["username"] = row[0], username
                LOGINS.labels("success").inc()
                return redirect(url_for("index"))
            add_failed_login(ip)
            LOGINS.labels("failure").inc()
            log.warning("failed login for %r from %s", username, ip)
            flash("Wrong username or password.")
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/health")
    @app.get("/healthz")
    def healthz():
        """Health check: are PostgreSQL and Redis reachable? (200 = ok, 503 = problem)"""
        status = {"postgres": "ok", "redis": "ok"}
        try:
            with get_db().cursor() as cur:
                cur.execute("SELECT 1")
        except psycopg2.Error:
            status["postgres"] = "error"
        try:
            get_redis().ping()
        except redis.RedisError:
            status["redis"] = "error"
        healthy = all(v == "ok" for v in status.values())
        return jsonify(status="ok" if healthy else "error", **status), (200 if healthy else 503)

    @app.get("/metrics")
    def metrics():
        """Metrics in Prometheus text format (nginx blocks this page from outside)."""
        return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}
