import json
import shutil
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from threading import Lock

from . import config

PURGE_LOCK = Lock()


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def database():
    with closing(sqlite3.connect(config.DATA / "scribe.sqlite3", timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA secure_delete = ON")
        yield db


def initialize():
    from . import accounts

    config.DATA.mkdir(parents=True, exist_ok=True)
    with database() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS records (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, folder TEXT NOT NULL,
                extension TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL,
                started_at TEXT, finished_at TEXT, phase TEXT, percent INTEGER,
                size INTEGER, total INTEGER, source_url TEXT, error TEXT,
                media TEXT, duration REAL, chat_status TEXT, chat_error TEXT,
                revision INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY, record_id TEXT NOT NULL
                    REFERENCES records(id) ON DELETE CASCADE,
                role TEXT NOT NULL, text TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS messages_record ON messages(record_id, id);
        """)
        accounts.initialize(db)
        if not any(c["name"] == "created_at" for c in db.execute("PRAGMA table_info(messages)")):
            db.execute("ALTER TABLE messages ADD COLUMN created_at TEXT")
        if not any(c["name"] == "chat_prompt_id" for c in db.execute("PRAGMA table_info(records)")):
            db.execute("ALTER TABLE records ADD COLUMN chat_prompt_id INTEGER")
        interrupted = db.execute(
            "SELECT * FROM records WHERE status IN ('uploading','downloading','running','stopping')"
        ).fetchall()
        db.execute("""UPDATE records SET status='failed', finished_at=?, percent=NULL,
            error='Служба перезапустилась во время распознавания.' WHERE status='running'""", (now(),))
        db.execute("""UPDATE records SET status='stopped', finished_at=?, phase='Остановлено', percent=NULL
            WHERE status='stopping'""", (now(),))
        db.execute("""UPDATE records SET status='upload_failed', source_url=NULL, percent=NULL,
            error='Загрузка прервалась при перезапуске.' WHERE status IN ('uploading','downloading')""")
        db.execute("""UPDATE records SET chat_status=NULL, revision=revision+1,
            chat_prompt_id=NULL, chat_error='Подготовка ответа прервалась при перезапуске.'
            WHERE chat_status IN ('running','stopping') OR (chat_status='queued' AND chat_prompt_id IS NULL)""")
        deleting = db.execute("SELECT id FROM records WHERE status='deleting'").fetchall()
    for row in deleting:
        purge(row["id"])
    for row in interrupted:
        if row["status"] in {"running", "stopping"}:
            remove_work(row)
        else:
            (directory(row) / "upload.part").unlink(missing_ok=True)
            source(row).unlink(missing_ok=True)


def row_for(db, record_id, actor=None):
    row = db.execute("""SELECT r.*, u.username AS owner FROM records r JOIN users u ON u.id=r.user_id
        WHERE r.id=?""", (record_id,)).fetchone()
    if row is None:
        raise Problem("Запись не найдена.", 404)
    if actor is not None and (not actor["is_admin"] and actor["id"] != row["user_id"]):
        raise Problem("Запись не найдена.", 404)
    return row


def get(record_id, actor=None):
    with database() as db:
        return row_for(db, record_id, actor)


def directory(row):
    return config.DATA / "records" / row["folder"]


def source(row):
    return directory(row) / ("source." + row["extension"])


def create(user_id, name, extension, size=None, url=None):
    record_id = uuid.uuid4().hex
    folder = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S") + "_" + record_id
    with database() as db:
        changed = db.execute("""INSERT INTO records (id,name,folder,extension,created_at,status,total,source_url,user_id)
            SELECT ?,?,?,?,?,?,?,?,id FROM users WHERE id=? AND blocked=0 AND deleting=0 AND must_change=0""",
            (record_id, name, folder, extension, now(), "waiting_url" if url else "uploading",
             size, url, user_id)).rowcount
        if not changed:
            raise Problem("Войдите снова.", 401)
    return get(record_id)


def update(record_id, **values):
    fields = ", ".join(f"{key}=?" for key in values)
    with database() as db:
        db.execute(f"UPDATE records SET {fields} WHERE id=?", (*values.values(), record_id))


def public(row):
    return {key: row[key] for key in row.keys() if key not in {"folder", "extension", "source_url", "user_id"}}


def history(actor):
    with database() as db:
        return [public(row) for row in db.execute("""SELECT r.*, u.username AS owner
            FROM records r JOIN users u ON u.id=r.user_id
            WHERE u.deleting=0 AND (? OR r.user_id=?) ORDER BY r.created_at DESC, r.folder DESC""",
            (actor["is_admin"], actor["id"]))]


def enqueue(record_id):
    with database() as db:
        changed = db.execute("""UPDATE records SET status='queued', started_at=NULL, finished_at=NULL,
            error=NULL, phase='В очереди', percent=NULL WHERE id=? AND status IN ('ready','failed','stopped')""",
            (record_id,)).rowcount
        if not changed:
            row_for(db, record_id)
            raise Problem("Эту запись сейчас нельзя поставить в очередь.", 409)


def request_stop(record_id):
    with database() as db:
        changed = db.execute("""UPDATE records SET
            status=CASE status WHEN 'queued' THEN 'stopped' ELSE 'stopping' END,
            phase=CASE status WHEN 'queued' THEN 'Остановлено' ELSE 'Остановка' END,
            finished_at=CASE status WHEN 'queued' THEN ? ELSE finished_at END,
            percent=NULL WHERE id=? AND status IN ('queued','running')""", (now(), record_id)).rowcount
        if not changed and row_for(db, record_id)["status"] not in {"stopping", "stopped"}:
            raise Problem("Транскрибация этой записи сейчас не выполняется.", 409)


def recognition_status(record_id):
    with database() as db:
        return db.execute("SELECT status FROM records WHERE id=?", (record_id,)).fetchone()["status"]


def progress(record_id, phase, percent):
    with database() as db:
        db.execute("UPDATE records SET phase=?, percent=? WHERE id=? AND status='running'",
                   (phase, percent, record_id))


def claim(status_column, waiting, **values):
    fields = ", ".join(f"{key}=?" for key in values)
    with database() as db:
        return db.execute(f"""UPDATE records SET {fields}
            WHERE id=(SELECT r.id FROM records r JOIN users u ON u.id=r.user_id
                WHERE r.{status_column}=? AND u.deleting=0 ORDER BY r.created_at,r.id LIMIT 1)
            RETURNING *""", (*values.values(), waiting)).fetchone()


def write_result(row, result):
    folder = directory(row)
    work = folder / "result.part"
    work.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    work.replace(folder / "result.json")


def remove_work(row):
    for name in ("work.wav", "play.mp4", "play.m4a", "result.part", "result.json"):
        (directory(row) / name).unlink(missing_ok=True)


def finish(row, media, duration):
    with database() as db:
        return db.execute("""UPDATE records SET status='done', phase='Готово', percent=100,
            finished_at=?, media=?, duration=? WHERE id=? AND status='running'""",
            (now(), media, duration, row["id"])).rowcount == 1


def finish_unsuccessful(record_id, error=None):
    with database() as db:
        db.execute("""UPDATE records SET
            status=CASE status WHEN 'stopping' THEN 'stopped' ELSE 'failed' END,
            phase=CASE status WHEN 'stopping' THEN 'Остановлено' ELSE phase END,
            error=CASE status WHEN 'stopping' THEN NULL ELSE ? END,
            finished_at=?, percent=NULL WHERE id=? AND status IN ('running','stopping')""",
            (error, now(), record_id))


def enqueue_chat(record_id, prompt):
    with database() as db:
        changed = db.execute("""UPDATE records SET chat_status='queued', chat_error=NULL, revision=revision+1
            WHERE id=? AND status='done' AND chat_status IS NULL""", (record_id,)).rowcount
        if not changed:
            row_for(db, record_id)
            raise Problem("Дождитесь готовности записи или предыдущего ответа.", 409)
        prompt_id = add_message(db, record_id, "user", prompt)
        db.execute("UPDATE records SET chat_prompt_id=? WHERE id=?", (prompt_id, record_id))


def add_message(db, record_id, role, content):
    # Keep identifiers distinct even when the most recent message was deleted.
    message_id = uuid.uuid4().int & ((1 << 53) - 1)
    db.execute("INSERT INTO messages (id,record_id,role,text,created_at) VALUES (?,?,?,?,?)",
               (message_id, record_id, role, content, datetime.now(timezone.utc).isoformat()))
    return message_id


def messages(record_id):
    with database() as db:
        return [dict(row) for row in db.execute(
            "SELECT id,role,text,created_at FROM messages WHERE record_id=? ORDER BY created_at,id", (record_id,)
        )]


def finish_chat(record_id, answer=None, error=None):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = row_for(db, record_id)
        if row["chat_status"] == "running" and answer:
            add_message(db, record_id, "assistant", answer)
        if row["chat_status"] in {"running", "stopping"}:
            db.execute("""UPDATE records SET chat_status=NULL, chat_prompt_id=NULL, chat_error=?,
                revision=revision+1 WHERE id=?""",
                ("Ответ остановлен." if row["chat_status"] == "stopping" else error, record_id))


def stop_chat(db, record_id):
    db.execute("""UPDATE records SET
        chat_status=CASE chat_status WHEN 'queued' THEN NULL ELSE 'stopping' END,
        chat_prompt_id=CASE chat_status WHEN 'queued' THEN NULL ELSE chat_prompt_id END,
        chat_error='Ответ остановлен.', revision=revision+1
        WHERE id=? AND chat_status IN ('queued','running')""", (record_id,))


def request_chat_stop(record_id):
    with database() as db:
        stop_chat(db, record_id)


def delete_message(record_id, message_id):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = row_for(db, record_id)
        if not db.execute("DELETE FROM messages WHERE id=? AND record_id=?", (message_id, record_id)).rowcount:
            raise Problem("Сообщение не найдено.", 404)
        if row["chat_prompt_id"] == message_id:
            stop_chat(db, record_id)
        db.execute("UPDATE records SET revision=revision+1 WHERE id=?", (record_id,))


def rename(record_id, name):
    with database() as db:
        if not db.execute("""UPDATE records SET name=? WHERE id=?
            AND status NOT IN ('waiting_url','downloading','deleting')""", (name, record_id)).rowcount:
            row_for(db, record_id)
            raise Problem("Дождитесь завершения загрузки записи.", 409)


def purge(record_id, actor=None):
    with PURGE_LOCK:
        delete_record(record_id, actor)


def purge_library(user_id=None):
    with PURGE_LOCK:
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT id,status,chat_status FROM records
                WHERE (? IS NULL OR user_id=?)""", (user_id, user_id)).fetchall()
            if any(row["status"] in {"uploading", "downloading", "running", "stopping"}
                   or row["chat_status"] in {"running", "stopping"} for row in rows):
                raise Problem("Дождитесь завершения загрузки, транскрибации или ответа и повторите удаление.", 409)
            db.execute("""UPDATE records SET status='deleting', chat_status=NULL, chat_prompt_id=NULL
                WHERE (? IS NULL OR user_id=?)""", (user_id, user_id))
        for row in rows:
            delete_record(row["id"], None)
    return len(rows)


def delete_record(record_id, actor):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = row_for(db, record_id, actor)
        if row["chat_status"] in {"running", "stopping"} or row["status"] in {"uploading", "downloading", "running", "stopping"}:
            raise Problem("Дождитесь завершения текущей операции.", 409)
        db.execute("UPDATE records SET status='deleting', chat_status=NULL WHERE id=?", (record_id,))
    try:
        shutil.rmtree(directory(row))
    except FileNotFoundError:
        if directory(row).exists():
            raise
    with database() as db:
        db.execute("DELETE FROM records WHERE id=?", (record_id,))
