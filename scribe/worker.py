import json
import logging
import sys
from threading import Event, Thread

from . import accounts, config, media, models, process, storage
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
        storage.progress(record_id, phase, percent)

    def check_cancelled():
        if storage.recognition_status(record_id) == "stopping":
            raise process.Cancelled

    try:
        try:
            playable, seconds = media.prepare(row, progress, check_cancelled)
            infer(record_id, seconds, check_cancelled)
        finally:
            (storage.directory(row) / "work.wav").unlink(missing_ok=True)
        if not storage.finish(row, playable, seconds):
            raise process.Cancelled
    except process.Cancelled:
        storage.remove_work(row)
        storage.finish_unsuccessful(record_id)
    except Exception as exc:
        storage.remove_work(row)
        if not isinstance(exc, Problem):
            LOG.exception("Transcription %s failed", record_id)
        message = str(exc) if isinstance(exc, Problem) else (
            "Ошибка обработки записи. Подробности доступны в журнале службы."
        )
        storage.finish_unsuccessful(record_id, error=message)


def infer(record_id, seconds, check_cancelled):
    # Native inference can hold the GIL for long periods. Keep it outside the HTTP process.
    try:
        process.run([sys.executable, "-m", "scribe.models", record_id, str(seconds)], check_cancelled)
    finally:
        models.remove_partial_downloads()


def respond(row):
    record_id = row["id"]

    def check_cancelled():
        if storage.get(record_id)["chat_status"] == "stopping":
            raise process.Cancelled

    try:
        result = json.loads(process.run([sys.executable, "-m", "scribe.chat", record_id],
                                        check_cancelled, capture_output=True))
    except process.Cancelled:
        storage.finish_chat(record_id)
    except Exception:
        LOG.exception("Chat %s failed", record_id)
        storage.finish_chat(record_id, error="Не удалось подготовить ответ.")
    else:
        storage.finish_chat(record_id, **result)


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
    models.remove_partial_downloads()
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
