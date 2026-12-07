"""FINSWING core logic: database, login, roles, audit log. No web framework needed."""
import base64, hashlib, hmac, json, re, secrets, sqlite3, threading, time

from . import config

ROLES = ("admin", "analyst", "viewer")
WRITERS = ("admin", "analyst")
DEFAULT_LIMITS = dict(equity=10000, risk_pct=1, daily_pct=3, dd_pct=10, min_rr=1.5)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AppError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


class _Conn:
    """sqlite3 connection that commits/rolls back AND closes at the end of a `with` block."""

    def __init__(self):
        path = config.db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.c = sqlite3.connect(str(path), timeout=30)
        self.c.row_factory = sqlite3.Row

    def __enter__(self):
        return self.c

    def __exit__(self, et, ev, tb):
        try:
            self.c.commit() if et is None else self.c.rollback()
        finally:
            self.c.close()
        return False


def db():
    return _Conn()


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE, pw TEXT, role TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS journal(id INTEGER PRIMARY KEY, user_id INT, asset TEXT, side TEXT, entry REAL, exit REAL, notes TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS reports(id INTEGER PRIMARY KEY, user_id INT, asset TEXT, market TEXT, decision TEXT, body TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS limits(user_id INTEGER PRIMARY KEY, equity REAL, risk_pct REAL, daily_pct REAL, dd_pct REAL, min_rr REAL);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, user_id INT, action TEXT, detail TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS agent_messages(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, agent_key TEXT NOT NULL,
    role TEXT NOT NULL, content TEXT NOT NULL, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_agent_messages ON agent_messages(user_id, agent_key, id);
CREATE TABLE IF NOT EXISTS desk_runs(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, asset TEXT, market TEXT,
    timeframe TEXT, status TEXT, decision TEXT, result TEXT, created TEXT);
CREATE INDEX IF NOT EXISTS idx_desk_runs ON desk_runs(user_id, id);
"""


def init_db():
    with db() as c:
        c.executescript(SCHEMA)
        cols = [r["name"] for r in c.execute("PRAGMA table_info(reports)")]
        if "run_id" not in cols:  # migration for databases created by earlier versions
            c.execute("ALTER TABLE reports ADD COLUMN run_id INTEGER")
        user_cols = [r["name"] for r in c.execute("PRAGMA table_info(users)")]
        if "google_sub" not in user_cols:
            c.execute("ALTER TABLE users ADD COLUMN google_sub TEXT")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_sub ON users(google_sub)")


def audit(uid, action, detail=""):
    with db() as c:
        c.execute("INSERT INTO audit(user_id,action,detail,created) VALUES(?,?,?,?)", (uid, action, detail, now()))


# ---------- passwords, login, tokens ----------

def _hash(pw, salt):
    return hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()


_FAILS, _FAILS_LOCK = {}, threading.Lock()


def reset_throttle():
    with _FAILS_LOCK:
        _FAILS.clear()


def _throttle_check(key, limit=8, window=900):
    with _FAILS_LOCK:
        recent = [t for t in _FAILS.get(key, []) if time.time() - t < window]
        _FAILS[key] = recent
        if len(recent) >= limit:
            raise AppError(429, "Too many failed logins. Wait 15 minutes and try again.")


def _throttle_fail(key):
    with _FAILS_LOCK:
        _FAILS.setdefault(key, []).append(time.time())


def register(email, password):
    email = (email or "").strip().lower()
    password = password or ""
    if not EMAIL_RE.match(email) or len(password) < 10:
        raise AppError(400, "Use a valid email and a password of at least 10 characters.")
    salt = secrets.token_bytes(16)
    stored = salt.hex() + ":" + _hash(password, salt)
    with db() as c:
        first = c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        if not first and (config.env("FINSWING_ALLOW_REGISTRATION", "true") or "true").lower() == "false":
            raise AppError(403, "Registration is closed on this server. Ask the admin to add you.")
        role = "admin" if first else "analyst"
        try:
            cur = c.execute("INSERT INTO users(email,pw,role,created) VALUES(?,?,?,?)", (email, stored, role, now()))
        except sqlite3.IntegrityError:
            raise AppError(409, "That email is already registered.")
        uid = cur.lastrowid
    audit(uid, "register", role)
    return uid


def login(email, password):
    email = (email or "").strip().lower()
    _throttle_check(email)
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if u:
        salt_hex, h = u["pw"].split(":")
        ok = hmac.compare_digest(_hash(password or "", bytes.fromhex(salt_hex)), h)
    else:
        _hash(password or "", b"\0" * 16)  # keep timing similar for unknown emails
        ok = False
    if not ok:
        _throttle_fail(email)
        raise AppError(401, "Wrong email or password.")
    audit(u["id"], "login")
    return make_token(u["id"])




def google_login(email, google_sub):
    """Create or link a user after the caller has verified Google's signed ID token."""
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email) or not google_sub:
        raise AppError(400, "Google did not provide a verified email and subject.")
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE google_sub=?", (google_sub,)).fetchone()
        if not u:
            u = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if u:
                c.execute("UPDATE users SET google_sub=? WHERE id=? AND (google_sub IS NULL OR google_sub=?)",
                          (google_sub, u["id"], google_sub))
            else:
                first = c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
                role = "admin" if first else "analyst"
                salt = secrets.token_bytes(16)
                random_pw = secrets.token_urlsafe(48)
                stored = salt.hex() + ":" + _hash(random_pw, salt)
                try:
                    cur = c.execute("INSERT INTO users(email,pw,role,created,google_sub) VALUES(?,?,?,?,?)",
                                    (email, stored, role, now(), google_sub))
                    uid = cur.lastrowid
                except sqlite3.IntegrityError:
                    u = c.execute("SELECT * FROM users WHERE email=? OR google_sub=?", (email, google_sub)).fetchone()
                    if not u:
                        raise AppError(409, "Could not create Google account. Please retry.")
                    uid = u["id"]
                if "uid" in locals():
                    audit(uid, "google_register", role)
                    return uid
        uid = u["id"]
    audit(uid, "google_login")
    return uid

def _secret():
    s = config.env("FINSWING_SECRET", "")
    if len(s) < 32:
        raise AppError(500, "Server is missing a real FINSWING_SECRET (32+ characters). Run ./setup.sh to generate one.")
    return s.encode()


def make_token(uid, ttl=86400):
    body = base64.urlsafe_b64encode(json.dumps({"uid": uid, "exp": time.time() + ttl}).encode()).decode()
    sig = hmac.new(_secret(), body.encode(), hashlib.sha256).hexdigest()
    return body + "." + sig


def user_from_token(token):
    try:
        body, sig = token.rsplit(".", 1)
        good = hmac.new(_secret(), body.encode(), hashlib.sha256).hexdigest()
        data = json.loads(base64.urlsafe_b64decode(body))
        if not hmac.compare_digest(sig, good) or data["exp"] < time.time():
            raise ValueError
    except AppError:
        raise
    except Exception:
        raise AppError(401, "Please log in again.")
    with db() as c:
        u = c.execute("SELECT id,email,role FROM users WHERE id=?", (data["uid"],)).fetchone()
    if not u:
        raise AppError(401, "Please log in again.")
    return dict(u)


def need_write(u):
    if u["role"] not in WRITERS:
        raise AppError(403, "Your role is read-only.")


# ---------- generic per-user tables ----------

def add(table, u, fields, values):
    need_write(u)
    cols = ",".join(fields) + ",user_id,created"
    with db() as c:
        cur = c.execute(f"INSERT INTO {table}({cols}) VALUES({','.join('?' * (len(fields) + 2))})",
                        (*values, u["id"], now()))
    audit(u["id"], "create_" + table, str(cur.lastrowid))
    return cur.lastrowid


def rows(table, u):
    with db() as c:
        return [dict(r) for r in c.execute(f"SELECT * FROM {table} WHERE user_id=? ORDER BY id DESC", (u["id"],))]


def get_limits(u):
    with db() as c:
        r = c.execute("SELECT * FROM limits WHERE user_id=?", (u["id"],)).fetchone()
    return dict(r) if r else dict(DEFAULT_LIMITS, user_id=u["id"])


def set_limits(u, v):
    need_write(u)
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0 for x in v.values()):
        raise AppError(400, "Every limit must be a number above zero.")
    with db() as c:
        c.execute("INSERT OR REPLACE INTO limits VALUES(?,?,?,?,?,?)",
                  (u["id"], v["equity"], v["risk_pct"], v["daily_pct"], v["dd_pct"], v["min_rr"]))
    audit(u["id"], "set_limits", json.dumps(v))


# ---------- admin ----------

def set_role(admin, target_id, role):
    if admin["role"] != "admin":
        raise AppError(403, "Admins only.")
    if role not in ROLES:
        raise AppError(400, "Role must be admin, analyst or viewer.")
    with db() as c:
        t = c.execute("SELECT role FROM users WHERE id=?", (target_id,)).fetchone()
        if not t:
            raise AppError(404, "No such user.")
        if t["role"] == "admin" and role != "admin":
            if c.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0] <= 1:
                raise AppError(400, "There must be at least one admin.")
        c.execute("UPDATE users SET role=? WHERE id=?", (role, target_id))
    audit(admin["id"], "set_role", f"{target_id}->{role}")


def list_users(admin):
    if admin["role"] != "admin":
        raise AppError(403, "Admins only.")
    with db() as c:
        return [dict(r) for r in c.execute("SELECT id,email,role,created FROM users ORDER BY id")]


def audit_log(admin, limit=200):
    if admin["role"] != "admin":
        raise AppError(403, "Admins only.")
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (int(limit),))]
