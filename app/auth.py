"""Single-user login: scrypt password hash, server-side sessions, brute-force lockout."""
import hashlib
import hmac
import logging
import os
import secrets
import threading
import time

from . import db

log = logging.getLogger("earshot.auth")

COOKIE = "earshot_session"
REMEMBER_SECONDS = 30 * 86400      # "keep me signed in"
SHORT_SECONDS = 12 * 3600          # otherwise
TOUCH_EVERY = 300                  # only write last_seen every 5 minutes
MIN_PASSWORD = 10

# Lockout: this many failures from one IP within the window locks that IP out.
MAX_FAILURES = 5
WINDOW = 15 * 60

DISABLED = os.environ.get("AUTH_DISABLED", "").strip().lower() in ("1", "true", "yes")

_setup_code: str | None = None
_fail_lock = threading.Lock()
_failures: dict[str, list[float]] = {}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY,
    username   TEXT NOT NULL,
    pw_hash    TEXT NOT NULL,
    created_at REAL NOT NULL,
    changed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    created_at REAL NOT NULL,
    last_seen  REAL NOT NULL,
    expires_at REAL NOT NULL,
    lifetime   REAL NOT NULL,
    ip         TEXT,
    user_agent TEXT
);
"""


# ---------- passwords ----------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = 2 ** 15, 8, 1
    dk = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=64 * 1024 * 1024, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, want = stored.split("$")
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                            maxmem=64 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(dk.hex(), want)
    except Exception:  # noqa: BLE001
        return False


# A fixed hash used when the username is wrong, so timing doesn't reveal it.
_DUMMY = hash_password(secrets.token_hex(8))


def password_problem(pw: str) -> str | None:
    if len(pw) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(pw) > 256:
        return "That password is too long."
    return None


# ---------- setup ----------

def init() -> None:
    global _setup_code
    with db.cursor() as c:
        c.executescript(SCHEMA)
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
    if DISABLED:
        log.warning("Login is DISABLED (AUTH_DISABLED=true). Only do this behind another login (SSO).")
        return
    if user() is None:
        _setup_code = "-".join(secrets.token_hex(2).upper() for _ in range(3))
        banner = "=" * 60
        log.warning("\n%s\n  No Earshot login exists yet.\n  Open Earshot and enter this setup code to create it:\n\n      %s\n\n%s",
                    banner, _setup_code, banner)


def setup_needed() -> bool:
    return not DISABLED and user() is None


def user() -> dict | None:
    with db.cursor() as c:
        row = c.execute("SELECT * FROM users ORDER BY id LIMIT 1").fetchone()
        return dict(row) if row else None


def create_user(code: str, username: str, password: str) -> dict:
    global _setup_code
    if not setup_needed():
        raise PermissionError("Setup is already done.")
    if not _setup_code or not hmac.compare_digest(code.strip().upper(), _setup_code):
        raise PermissionError("That setup code isn't right. It's printed in the container log.")
    now = time.time()
    with db.cursor() as c:
        c.execute("INSERT INTO users (username, pw_hash, created_at, changed_at) VALUES (?, ?, ?, ?)",
                  (username, hash_password(password), now, now))
    _setup_code = None
    log.info("Login created for %s", username)
    return user()


def set_password(password: str) -> None:
    u = user()
    now = time.time()
    with db.cursor() as c:
        if u is None:
            c.execute("INSERT INTO users (username, pw_hash, created_at, changed_at) VALUES (?, ?, ?, ?)",
                      ("admin", hash_password(password), now, now))
        else:
            c.execute("UPDATE users SET pw_hash = ?, changed_at = ? WHERE id = ?", (hash_password(password), now, u["id"]))


# ---------- lockout ----------

def locked_out(ip: str) -> int:
    """Seconds until this IP may try again (0 = not locked)."""
    now = time.time()
    with _fail_lock:
        hits = [t for t in _failures.get(ip, []) if now - t < WINDOW]
        _failures[ip] = hits
        if len(hits) >= MAX_FAILURES:
            return int(WINDOW - (now - hits[0])) + 1
    return 0


def record_failure(ip: str) -> None:
    with _fail_lock:
        _failures.setdefault(ip, []).append(time.time())
    log.warning("Failed login from %s", ip)


def clear_failures(ip: str) -> None:
    with _fail_lock:
        _failures.pop(ip, None)


def check_login(username: str, password: str) -> dict | None:
    u = user()
    if u is None or not hmac.compare_digest(username.strip().lower(), u["username"].lower()):
        verify_password(password, _DUMMY)  # same cost either way
        return None
    return u if verify_password(password, u["pw_hash"]) else None


# ---------- sessions ----------

def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id: int, remember: bool, ip: str, ua: str) -> tuple[str, int]:
    token = secrets.token_urlsafe(32)
    now = time.time()
    life = REMEMBER_SECONDS if remember else SHORT_SECONDS
    with db.cursor() as c:
        c.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, last_seen, expires_at, lifetime, ip, user_agent) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_h(token), user_id, now, now, now + life, life, ip, (ua or "")[:200]),
        )
    return token, life


def session_user(token: str | None) -> dict | None:
    if not token or len(token) > 100:
        return None
    now = time.time()
    with db.cursor() as c:
        row = c.execute("SELECT * FROM sessions WHERE token_hash = ?", (_h(token),)).fetchone()
        if row is None:
            return None
        if row["expires_at"] < now:
            c.execute("DELETE FROM sessions WHERE token_hash = ?", (row["token_hash"],))
            return None
        if now - row["last_seen"] > TOUCH_EVERY:  # sliding expiry
            c.execute("UPDATE sessions SET last_seen = ?, expires_at = ? WHERE token_hash = ?",
                      (now, now + row["lifetime"], row["token_hash"]))
        u = c.execute("SELECT * FROM users WHERE id = ?", (row["user_id"],)).fetchone()
        return dict(u) if u else None


def end_session(token: str | None) -> None:
    if token:
        with db.cursor() as c:
            c.execute("DELETE FROM sessions WHERE token_hash = ?", (_h(token),))


def end_other_sessions(token: str | None) -> int:
    with db.cursor() as c:
        cur = c.execute("DELETE FROM sessions WHERE token_hash != ?", (_h(token or ""),))
        return cur.rowcount


def end_all_sessions() -> None:
    with db.cursor() as c:
        c.execute("DELETE FROM sessions")


def session_count() -> int:
    with db.cursor() as c:
        return c.execute("SELECT COUNT(*) FROM sessions WHERE expires_at > ?", (time.time(),)).fetchone()[0]
