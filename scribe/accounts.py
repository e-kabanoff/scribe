import hashlib
import hmac
import re
import secrets
import time
from collections import OrderedDict
from threading import BoundedSemaphore, Lock

from . import config, storage
from .storage import Problem

SESSION_SECONDS = 7 * 24 * 60 * 60
PASSWORD_LIMIT = 256
USERNAME = re.compile(r"[a-z0-9][a-z0-9_.-]{2,31}")
FLAGS = {
    "upper": ("заглавную букву", str.isupper),
    "lower": ("строчную букву", str.islower),
    "digit": ("цифру", str.isdecimal),
    "symbol": ("специальный знак", lambda char: not char.isalnum() and not char.isspace()),
}
HASH_SLOTS = BoundedSemaphore(3)
ATTEMPTS = OrderedDict()
ATTEMPTS_LOCK = Lock()


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL, created_at TEXT NOT NULL,
            is_admin INTEGER NOT NULL DEFAULT 0, must_change INTEGER NOT NULL DEFAULT 0,
            blocked INTEGER NOT NULL DEFAULT 0, deleting INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            expires_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
        CREATE TABLE IF NOT EXISTS password_policy (
            id INTEGER PRIMARY KEY CHECK(id=1), min_length INTEGER NOT NULL, max_length INTEGER NOT NULL,
            upper INTEGER NOT NULL, lower INTEGER NOT NULL, digit INTEGER NOT NULL, symbol INTEGER NOT NULL
        );
        INSERT OR IGNORE INTO password_policy VALUES (1,8,128,0,0,0,0);
    """)
    db.execute("BEGIN IMMEDIATE")
    if not any(c["name"] == "theme" for c in db.execute("PRAGMA table_info(users)")):
        db.execute("ALTER TABLE users ADD COLUMN theme TEXT NOT NULL DEFAULT 'light'")
    admin = db.execute("SELECT id FROM users WHERE username='admin'").fetchone()
    if admin is None:
        db.execute("""INSERT INTO users (username,password_hash,created_at,is_admin,must_change)
            VALUES ('admin',?,?,1,1)""", (password_hash(config.INITIAL_ADMIN_PASSWORD), storage.now()))
        admin = db.execute("SELECT id FROM users WHERE username='admin'").fetchone()
    if not any(col["name"] == "user_id" for col in db.execute("PRAGMA table_info(records)")):
        db.execute("ALTER TABLE records ADD COLUMN user_id INTEGER REFERENCES users(id)")
    db.execute("UPDATE records SET user_id=? WHERE user_id IS NULL", (admin["id"],))
    db.execute("CREATE INDEX IF NOT EXISTS records_user ON records(user_id)")


def password_digest(password, salt):
    if not HASH_SLOTS.acquire(timeout=2):
        raise Problem("Слишком много попыток. Повторите чуть позже.", 429)
    try:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=32768, r=8, p=1,
                              maxmem=64 * 1024**2, dklen=32)
    finally:
        HASH_SLOTS.release()


def password_hash(password):
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{password_digest(password, salt).hex()}"


def verified(password, encoded):
    salt, expected = encoded.split(":")
    return hmac.compare_digest(password_digest(password, bytes.fromhex(salt)).hex(), expected)


def text_field(data, field, limit):
    value = data.get(field)
    if not isinstance(value, str) or not 1 <= len(value) <= limit or any(
        0xD800 <= ord(char) <= 0xDFFF for char in value
    ):
        raise Problem("Проверьте длину и содержание полей.")
    return value


def policy(db=None):
    if db is None:
        with storage.database() as connection:
            return policy(connection)
    row = db.execute("SELECT * FROM password_policy WHERE id=1").fetchone()
    return {"min_length": row["min_length"], "max_length": row["max_length"],
            **{name: bool(row[name]) for name in FLAGS}}


def change_policy(data):
    minimum, maximum = data.get("min_length"), data.get("max_length")
    if (type(minimum) is not int or type(maximum) is not int
            or not 1 <= minimum <= maximum <= PASSWORD_LIMIT
            or any(type(data.get(name)) is not bool for name in FLAGS)):
        raise Problem(f"Укажите допустимую длину пароля от 1 до {PASSWORD_LIMIT} символов.")
    with storage.database() as db:
        db.execute("""UPDATE password_policy SET min_length=?,max_length=?,upper=?,lower=?,digit=?,symbol=?
            WHERE id=1""", (minimum, maximum, *(data[name] for name in FLAGS)))
    return policy()


def validate_password(password, settings):
    minimum, maximum = settings["min_length"], settings["max_length"]
    if not minimum <= len(password) <= maximum or not password.strip():
        raise Problem(f"Длина пароля должна быть от {minimum} до {maximum} символов.")
    required = [label for name, (label, check) in FLAGS.items()
                if settings[name] and not any(check(char) for char in password)]
    if required:
        raise Problem("Добавьте в пароль " + ", ".join(required) + ".")


def register(data):
    username = text_field(data, "username", 32).lower()
    if not USERNAME.fullmatch(username):
        raise Problem("Имя должно содержать от 3 до 32 латинских букв, цифр, точек, дефисов или подчёркиваний.")
    password = text_field(data, "password", PASSWORD_LIMIT)
    validate_password(password, policy())
    encoded = password_hash(password)
    with storage.database() as db:
        db.execute("BEGIN IMMEDIATE")
        validate_password(password, policy(db))
        inserted = db.execute("""INSERT OR IGNORE INTO users (username,password_hash,created_at)
            VALUES (?,?,?) RETURNING *""", (username, encoded, storage.now())).fetchone()
        if inserted is None:
            raise Problem("Это имя уже занято.", 409)
        return public(inserted), create_session(db, inserted["id"])


def public(row):
    return {"id": row["id"], "username": row["username"], "is_admin": bool(row["is_admin"]),
            "must_change": bool(row["must_change"]), "theme": row["theme"]}


def set_theme(user_id, theme):
    if theme not in ("light", "dark"):
        raise Problem("Выберите светлую или тёмную тему.")
    with storage.database() as db:
        db.execute("UPDATE users SET theme=? WHERE id=?", (theme, user_id))


def login(data):
    username = text_field(data, "username", 32).lower()
    password = text_field(data, "password", PASSWORD_LIMIT)
    with ATTEMPTS_LOCK:
        now = time.monotonic()
        expires, count = ATTEMPTS.pop(username, (0, 0))
        if expires <= now:
            expires, count = now + 60, 0
        ATTEMPTS[username] = expires, count + 1
        if len(ATTEMPTS) > 2048:
            ATTEMPTS.popitem(last=False)
        if count >= 8:
            raise Problem("Слишком много попыток входа. Повторите через минуту.", 429)
    with storage.database() as db:
        user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    dummy = "0" * 32 + ":" + "0" * 64
    if not verified(password, user["password_hash"] if user else dummy) or user is None:
        raise Problem("Неверное имя или пароль.", 401)
    with storage.database() as db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
        if not current or current["password_hash"] != user["password_hash"]:
            raise Problem("Неверное имя или пароль.", 401)
        if current["blocked"] or current["deleting"]:
            raise Problem("Учётная запись заблокирована.", 403)
        token = create_session(db, user["id"])
    with ATTEMPTS_LOCK:
        ATTEMPTS.pop(username, None)
    return public(current), token


def token_hash(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def create_session(db, user_id):
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
    db.execute("INSERT INTO sessions VALUES (?,?,?)", (token_hash(token), user_id, now + SESSION_SECONDS))
    return token


def session(token):
    if not token:
        return None
    with storage.database() as db:
        row = db.execute("""SELECT users.* FROM sessions JOIN users ON users.id=sessions.user_id
            WHERE sessions.token_hash=? AND sessions.expires_at>? AND blocked=0 AND deleting=0""",
            (token_hash(token), int(time.time()))).fetchone()
    return public(row) if row else None


def logout(token):
    if token:
        with storage.database() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))


def change_password(user, data):
    current = text_field(data, "current_password", PASSWORD_LIMIT)
    new = text_field(data, "password", PASSWORD_LIMIT)
    with storage.database() as db:
        row = db.execute("SELECT password_hash FROM users WHERE id=?", (user["id"],)).fetchone()
    if row is None or not verified(current, row["password_hash"]):
        raise Problem("Текущий пароль указан неверно.")
    if current == new:
        raise Problem("Задайте пароль, отличный от текущего.")
    validate_password(new, policy())
    encoded = password_hash(new)
    with storage.database() as db:
        db.execute("BEGIN IMMEDIATE")
        validate_password(new, policy(db))
        changed = db.execute("""UPDATE users SET password_hash=?,must_change=0
            WHERE id=? AND password_hash=? AND blocked=0 AND deleting=0 RETURNING *""",
            (encoded, user["id"], row["password_hash"])).fetchone()
        if changed is None:
            raise Problem("Войдите снова.", 401)
        db.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        return public(changed), create_session(db, user["id"])


def users():
    with storage.database() as db:
        return [dict(row) for row in db.execute("""SELECT u.id,u.username,u.is_admin,u.created_at,
            u.blocked,u.deleting,(SELECT count(*) FROM records WHERE user_id=u.id) AS records
            FROM users u ORDER BY u.is_admin DESC, u.username""")]


def manage(user_id, *, blocked=True, deleting=False):
    with storage.database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            raise Problem("Пользователь не найден.", 404)
        if row["is_admin"]:
            raise Problem("Учётная запись администратора защищена от удаления и блокировки.", 409)
        if row["deleting"] and not deleting:
            raise Problem("Учётная запись уже удаляется.", 409)
        db.execute("UPDATE users SET blocked=?, deleting=? WHERE id=?", (blocked, deleting, user_id))
        if blocked:
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def purge_deleted():
    with storage.database() as db:
        ids = db.execute("SELECT id FROM users WHERE deleting=1").fetchall()
    for user in ids:
        with storage.database() as db:
            records = db.execute("""SELECT id FROM records WHERE user_id=?
                AND status NOT IN ('uploading','downloading','running','stopping')
                AND coalesce(chat_status,'') NOT IN ('running','stopping')""", (user["id"],)).fetchall()
        for row in records:
            try:
                storage.purge(row["id"])
            except Problem as exc:
                if exc.status not in {404, 409}:
                    raise
        with storage.database() as db:
            db.execute("""DELETE FROM users WHERE id=? AND deleting=1
                AND NOT EXISTS (SELECT 1 FROM records WHERE user_id=users.id)""", (user["id"],))
