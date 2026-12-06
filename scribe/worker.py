import logging
import subprocess
import sys
from threading import Event, Thread

from . import accounts, chat, config, media, storage
from .storage import Problem

LOG = logging.getLogger(__name__)


def download(row):
    try:
        media.download(row)
    except Exception as exc:
        message = str(exc) if isinstance(exc, Problem) else "Не удалось получить файл по ссылке."
        if not isinstance(exc, Problem):
            LOG.warning("Download %s failed (%s)", row["id"], type(exc).__name__)
        storage.update(row["id"], status="upload_failed", error=message, source_url=None, percent=None)


def recognize(row):
    record_id = row["id"]

    def progress(phase, percent):
        storage.update(record_id, phase=phase, percent=percent)

    try:
        try:
            playable, seconds = media.prepare(row, progress)
            infer(record_id, seconds)
        finally:
            (storage.directory(row) / "work.wav").unlink(missing_ok=True)
        storage.finish(row, playable, seconds)
    except Exception as exc:
        storage.remove_work(row)
        if not isinstance(exc, Problem):
            LOG.exception("Transcription %s failed", record_id)
        message = str(exc) if isinstance(exc, Problem) else (
            "Ошибка обработки записи. Подробности доступны в журнале службы."
        )
        storage.update(record_id, status="failed", finished_at=storage.now(), percent=None, error=message)


def infer(record_id, seconds):
    # Native inference can hold the GIL for long periods. Keep it outside the HTTP process.
    subprocess.run([sys.executable, "-m", "scribe.models", record_id, str(seconds)], check=True)


def respond(row):
    try:
        answer = chat.answer(row)
    except Exception as exc:
        if not isinstance(exc, Problem):
            LOG.exception("Chat %s failed", row["id"])
        message = str(exc) if isinstance(exc, Problem) else "Не удалось подготовить ответ."
        storage.finish_chat(row["id"], error=message)
    else:
        storage.finish_chat(row["id"], answer=answer)


def watch(stop, take, handle):
    while not stop.is_set():
        try:
            item = take()
            if item is None:
                stop.wait(0.65)
            else:
                handle(item)
        except Exception:
            LOG.exception("Background operation failed")
            stop.wait(2)


def clean_accounts(stop):
    while not stop.is_set():
        try:
            accounts.purge_deleted()
        except Exception:
            LOG.exception("Account cleanup failed")
        stop.wait(1)


def start():
    stop = Event()
    jobs = [
        ("download", lambda: storage.claim("status", "waiting_url", status="downloading",
                                           phase="Загрузка по ссылке"), download),
        ("recognition", lambda: storage.claim("status", "queued", status="running",
                                              started_at=storage.now(), phase="Подготовка записи", percent=3),
         recognize),
    ]
    if config.CHAT_ENABLED:
        jobs.append(("chat", lambda: storage.claim("chat_status", "queued", chat_status="running"), respond))
    for name, take, handle in jobs:
        Thread(name=name, target=watch, args=(stop, take, handle), daemon=True).start()
    Thread(name="account-cleanup", target=clean_accounts, args=(stop,), daemon=True).start()
    return stop
