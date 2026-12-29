import hashlib
import os
import random
import secrets
import sqlite3
import time
from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
BUDGET = int(os.environ.get("BUDGET", 200))
MAX_TRIES, LOCK_SECONDS = 5, 300
IS_VERCEL = bool(os.environ.get("VERCEL"))


def _get_database_url():
    for var in (
        "DATABASE_URL",
        "POSTGRES_URL",
        "DATABASE_URL_UNPOOLED",
        "POSTGRES_URL_NON_POOLING",
    ):
        val = os.environ.get(var, "").strip()
        if val:
            if val.startswith("postgres://"):
                val = "postgresql://" + val[len("postgres://") :]
            return val
    return ""


DATABASE_URL = _get_database_url()
USE_POSTGRES = bool(DATABASE_URL)
DB_PATH = os.environ.get("SANTA_DB", os.path.join(BASE, "santa.db"))
ALLOW_EPHEMERAL_SQLITE = os.environ.get("ALLOW_EPHEMERAL_SQLITE") == "1"
DB_CONFIG_ERROR = IS_VERCEL and not USE_POSTGRES and not ALLOW_EPHEMERAL_SQLITE

if USE_POSTGRES:
    import psycopg
    from psycopg.rows import dict_row

    INTEGRITY_ERRORS = (psycopg.IntegrityError,)
else:
    INTEGRITY_ERRORS = (sqlite3.IntegrityError,)


def secret_key():
    """Return a persistent secret key so logins and CSRF tokens survive restarts."""
    env_key = os.environ.get("SECRET_KEY", "").strip()
    if env_key:
        return env_key
    if DATABASE_URL:
        return hashlib.sha256(f"santa-circle-session:{DATABASE_URL}".encode()).hexdigest()
    if IS_VERCEL:
        return secrets.token_hex(32)
    path = os.path.join(BASE, "secret.key")
    try:
        with open(path, "x") as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    with open(path) as f:
        return f.read().strip()


app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = secret_key()
app.config.update(
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=IS_VERCEL,
)

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS groups(
  code TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  gift_date TEXT,
  drawn INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS members(
  id INTEGER PRIMARY KEY,
  code TEXT NOT NULL,
  name TEXT NOT NULL COLLATE NOCASE,
  pin TEXT NOT NULL,
  wish TEXT DEFAULT '',
  is_host INTEGER DEFAULT 0,
  target INTEGER,
  fails INTEGER DEFAULT 0,
  locked_until REAL DEFAULT 0,
  UNIQUE(code, name)
);
"""

POSTGRES_SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS groups(
      code TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      gift_date TEXT,
      drawn INTEGER DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS members(
      id SERIAL PRIMARY KEY,
      code TEXT NOT NULL REFERENCES groups(code) ON DELETE CASCADE,
      name TEXT NOT NULL,
      pin TEXT NOT NULL,
      wish TEXT DEFAULT '',
      is_host INTEGER DEFAULT 0,
      target INTEGER,
      fails INTEGER DEFAULT 0,
      locked_until DOUBLE PRECISION DEFAULT 0
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS members_code_lower_name_idx
      ON members (code, LOWER(name))
    """,
]

_schema_ready = False


def _q(sql):
    return sql.replace("?", "%s") if USE_POSTGRES else sql


def db():
    if DB_CONFIG_ERROR:
        abort(503)
    if "db" not in g:
        if USE_POSTGRES:
            g.db = psycopg.connect(
                DATABASE_URL,
                row_factory=dict_row,
                connect_timeout=10,
                prepare_threshold=None,
            )
        else:
            con = sqlite3.connect(DB_PATH, timeout=10)
            con.row_factory = sqlite3.Row
            g.db = con
    return g.db


def q_exec(sql, params=()):
    return db().execute(_q(sql), params)


def q_one(sql, params=()):
    return q_exec(sql, params).fetchone()


def q_all(sql, params=()):
    return q_exec(sql, params).fetchall()


def ensure_schema():
    global _schema_ready
    if _schema_ready or DB_CONFIG_ERROR:
        return
    con = db()
    if USE_POSTGRES:
        for stmt in POSTGRES_SCHEMA:
            con.execute(stmt)
        con.commit()
    else:
        con.executescript(SQLITE_SCHEMA)
        con.commit()
    _schema_ready = True


def lock_group(code):
    """Acquire a write lock on the group row so join and draw cannot race."""
    con = db()
    if USE_POSTGRES:
        return con.execute(
            "SELECT * FROM groups WHERE code=%s FOR UPDATE", (code,)
        ).fetchone()
    con.execute("BEGIN IMMEDIATE")
    return con.execute("SELECT * FROM groups WHERE code=?", (code,)).fetchone()


if not USE_POSTGRES and not DB_CONFIG_ERROR:
    _con = sqlite3.connect(DB_PATH)
    try:
        _con.executescript(SQLITE_SCHEMA)
        _con.commit()
    finally:
        _con.close()
    _schema_ready = True


@app.teardown_appcontext
def close(_):
    con = g.pop("db", None)
    if con is not None:
        con.close()


@app.before_request
def before_req():
    if request.endpoint == "static" or request.endpoint == "health":
        return
    if DB_CONFIG_ERROR:
        return render_template("setup.html"), 503
    ensure_schema()
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and request.form.get("csrf") != session["csrf"]:
        abort(400, "Page expired. Go back, refresh and try again.")


@app.context_processor
def common():
    return {"budget": BUDGET}


def get_group(code):
    row = q_one("SELECT * FROM groups WHERE code=?", (code.upper(),))
    if not row:
        abort(404)
    return row


def me(code):
    mid = session.get("members", {}).get(code)
    return (
        q_one("SELECT * FROM members WHERE id=? AND code=?", (mid, code))
        if mid
        else None
    )


def login_as(code, mid):
    members = dict(session.get("members", {}))
    members[code] = mid
    session["members"] = members


def clean(field, limit=30):
    return " ".join(request.form.get(field, "").split())[:limit]


def valid(name, pin):
    if not name:
        return "Enter your name."
    if not (pin.isascii() and pin.isdigit() and 4 <= len(pin) <= 8):
        return "PIN must be 4 to 8 digits."
    return None


def add_member(code, name, pin, host=0):
    hashed = generate_password_hash(pin)
    if USE_POSTGRES:
        row = q_one(
            "INSERT INTO members(code,name,pin,is_host) VALUES(?,?,?,?) RETURNING id",
            (code, name, hashed, host),
        )
        return row["id"]
    return q_exec(
        "INSERT INTO members(code,name,pin,is_host) VALUES(?,?,?,?)",
        (code, name, hashed, host),
    ).lastrowid


@app.get("/health")
def health():
    if DB_CONFIG_ERROR:
        return (
            jsonify(
                status="error",
                reason="Missing DATABASE_URL / POSTGRES_URL environment variable on Vercel.",
            ),
            503,
        )
    try:
        ensure_schema()
        q_one("SELECT 1 AS ok")
        return jsonify(
            status="ok",
            database="postgres" if USE_POSTGRES else "sqlite",
        )
    except Exception as exc:
        return jsonify(status="error", reason=str(exc)), 500


@app.get("/")
def home():
    return render_template("home.html")


@app.post("/create")
def create():
    group, name, pin = clean("group", 40), clean("name"), request.form.get("pin", "")
    error = valid(name, pin) or (None if group else "Enter a group name.")
    if error:
        flash(error)
        return redirect(url_for("home") + "#create")
    con = db()
    code = None
    for _ in range(5):
        candidate = "".join(
            secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6)
        )
        try:
            q_exec(
                "INSERT INTO groups(code,name,gift_date) VALUES(?,?,?)",
                (candidate, group, clean("gift_date", 10)),
            )
            code = candidate
            break
        except INTEGRITY_ERRORS:
            con.rollback()
    if not code:
        flash("Could not create a group code. Please try again.")
        return redirect(url_for("home") + "#create")
    mid = add_member(code, name, pin, host=1)
    con.commit()
    login_as(code, mid)
    return redirect(url_for("room", code=code))


@app.post("/find")
def find():
    code = clean("code", 6).upper()
    if not q_one("SELECT 1 AS found FROM groups WHERE code=?", (code,)):
        flash("No group found with that code.")
        return redirect(url_for("home"))
    return redirect(url_for("room", code=code))


@app.get("/g/<code>")
def room(code):
    group = get_group(code)
    code = group["code"]
    user = me(code)
    members = q_all(
        "SELECT id,name,is_host FROM members WHERE code=? ORDER BY id", (code,)
    )
    friend = None
    if user and group["drawn"] and user["target"] is not None:
        friend = q_one(
            "SELECT name,wish FROM members WHERE id=?", (user["target"],)
        )
    return render_template(
        "room.html",
        group=group,
        user=user,
        members=members,
        friend=friend,
        invite=url_for("room", code=code, _external=True),
    )


@app.post("/g/<code>/join")
def join(code):
    group = get_group(code)
    code = group["code"]
    name, pin = clean("name"), request.form.get("pin", "")
    con = db()
    locked_group = lock_group(code)
    err = valid(name, pin)
    if locked_group["drawn"]:
        con.rollback()
        flash("Names are already drawn, so no one new can join.")
    elif err:
        con.rollback()
        flash(err)
    else:
        try:
            mid = add_member(code, name, pin)
            con.commit()
            login_as(code, mid)
        except INTEGRITY_ERRORS:
            con.rollback()
            flash("That name is taken. If it is you, log in instead.")
    return redirect(url_for("room", code=code))


@app.post("/g/<code>/login")
def login(code):
    code = get_group(code)["code"]
    row = q_one(
        "SELECT * FROM members WHERE code=? AND LOWER(name)=LOWER(?)",
        (code, clean("name")),
    )
    now = time.time()
    if row and row["locked_until"] > now:
        flash("Too many wrong PINs. Try again in 5 minutes.")
    elif row and check_password_hash(row["pin"], request.form.get("pin", "")):
        q_exec("UPDATE members SET fails=0 WHERE id=?", (row["id"],))
        db().commit()
        login_as(code, row["id"])
    else:
        if row:
            fails = row["fails"] + 1
            locked = now + LOCK_SECONDS if fails >= MAX_TRIES else 0
            q_exec(
                "UPDATE members SET fails=?, locked_until=? WHERE id=?",
                (0 if locked else fails, locked, row["id"]),
            )
            db().commit()
        flash("Wrong name or PIN.")
    return redirect(url_for("room", code=code))


@app.post("/g/<code>/logout")
def logout(code):
    members = dict(session.get("members", {}))
    members.pop(code.upper(), None)
    session["members"] = members
    return redirect(url_for("room", code=code))


@app.post("/g/<code>/wish")
def wish(code):
    code = get_group(code)["code"]
    user = me(code) or abort(403)
    q_exec("UPDATE members SET wish=? WHERE id=?", (clean("wish", 200), user["id"]))
    db().commit()
    flash("Wishlist saved.")
    return redirect(url_for("room", code=code))


@app.post("/g/<code>/remove/<int:mid>")
def remove(code, mid):
    group = get_group(code)
    user = me(group["code"])
    if not user or not user["is_host"]:
        abort(403)
    q_exec(
        "DELETE FROM members WHERE id=? AND code=? AND is_host=0 AND "
        "(SELECT drawn FROM groups WHERE code=?)=0",
        (mid, group["code"], group["code"]),
    )
    db().commit()
    return redirect(url_for("room", code=group["code"]))


@app.post("/g/<code>/draw")
def draw(code):
    code = get_group(code)["code"]
    user = me(code)
    if not user or not user["is_host"]:
        abort(403)
    con = db()
    locked_group = lock_group(code)
    ids = [r["id"] for r in q_all("SELECT id FROM members WHERE code=?", (code,))]
    if locked_group["drawn"]:
        con.rollback()
        flash("Names were already drawn.")
    elif len(ids) < 3:
        con.rollback()
        flash("Need at least 3 friends to draw.")
    else:
        # Shuffle into one circle: nobody gets themself, everyone gets a different friend.
        random.SystemRandom().shuffle(ids)
        for giver, receiver in zip(ids, ids[1:] + ids[:1]):
            q_exec("UPDATE members SET target=? WHERE id=?", (receiver, giver))
        q_exec("UPDATE groups SET drawn=1 WHERE code=?", (code,))
        con.commit()
    return redirect(url_for("room", code=code))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
