import json
import logging
import re
import signal
import socket
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Thread
from urllib.parse import unquote, urlsplit

from . import __version__, accounts, config, media, storage, worker
from .storage import Problem

WEB = Path(__file__).with_name("web")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/fox.png": ("fox.png", "image/png"),
}
RECORD_ROUTE = re.compile(r"/api/records/([a-f0-9]{32})(?:/(start|stop|media|result|chat|chat/stop|rename|chat/[0-9]{1,16}))?")
USER_ROUTE = re.compile(r"/api/admin/users/([1-9][0-9]{0,17})(?:/(block|unblock))?")
SESSION_COOKIE = "scribe_session"
LOG = logging.getLogger(__name__)
UPLOADS = BoundedSemaphore(3)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Scribe"
    sys_version = ""

    def setup(self):
        self.request.settimeout(45)
        super().setup()

    def log_message(self, _format, *_args):
        return

    def headers_for(self, status, content_type, length, **headers):
        self.response_started = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; base-uri 'none'; "
                         "frame-ancestors 'none'; form-action 'self'")
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), str(value))
        self.end_headers()
        self.close_connection = True

    def reply(self, body, content_type, status=200, **headers):
        self.headers_for(status, content_type, len(body), **headers)
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, data, status=200, **headers):
        self.reply(json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", status, **headers)

    def body_size(self, limit):
        lengths = self.headers.get_all("Content-Length", [])
        if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,14}", lengths[0])
                or self.headers.get("Transfer-Encoding") is not None):
            raise Problem("Запрос должен содержать размер файла или сообщения.", 411)
        size = int(lengths[0])
        if size > limit:
            raise Problem("Превышен допустимый размер.", 413)
        return size

    def json_object(self):
        if self.headers.get_content_type() != "application/json":
            raise Problem("Ожидается текстовый запрос.", 415)
        try:
            body = json.loads(self.rfile.read(self.body_size(32768)))
        except (ValueError, UnicodeError):
            raise Problem("Повреждён текстовый запрос.") from None
        if not isinstance(body, dict):
            raise Problem("Ожидается объект JSON.")
        return body

    def json_body(self, field, limit):
        value = self.json_object().get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise Problem("Проверьте длину и содержание запроса.")
        return value.strip()

    def upload(self, actor):
        name, ext = media.local_name(unquote(self.headers.get("X-File-Name", "")))
        total = self.body_size(config.MAX_BYTES)
        if not total:
            raise Problem("Файл пуст.")
        if not UPLOADS.acquire(blocking=False):
            raise Problem("Идут другие загрузки. Повторите попытку чуть позже.", 429)
        try:
            row = storage.create(actor["id"], name, ext, size=total)
            try:
                media.store_upload(row, self.rfile.read1, total, time.monotonic() + 7200)
            except Exception:
                storage.update(row["id"], status="upload_failed", error="Загрузка файла прервалась.", percent=None)
                raise
            self.json(storage.public(storage.get(row["id"])), 201)
        finally:
            UPLOADS.release()

    def session_token(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        cookie = cookies.get(SESSION_COOKIE)
        if cookie and re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie.value):
            return cookie.value
        return ""

    def session_cookie(self, token):
        # Default cookie path is the API directory, including any public nginx prefix.
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
        max_age = accounts.SESSION_SECONDS if token else 0
        return f"{SESSION_COOKIE}={token}; Max-Age={max_age}; HttpOnly; SameSite=Strict{secure}"

    def signed_in(self, result, status=200):
        user, token = result
        self.json({"user": user, "policy": accounts.policy()}, status, Set_Cookie=self.session_cookie(token))

    def admin_route(self, path, actor, reading):
        if not actor["is_admin"]:
            raise Problem("Доступно только администратору.", 403)
        if reading and path == "/api/admin/users":
            self.json(accounts.users())
            return
        if self.command == "DELETE" and path == "/api/admin/records":
            self.json({"deleted": storage.purge_library()})
            return
        if self.command == "POST" and path == "/api/admin/policy":
            self.json(accounts.change_policy(self.json_object()))
            return
        match = USER_ROUTE.fullmatch(path)
        if match:
            user_id, action = match.groups()
            if self.command == "POST" and action:
                accounts.manage(int(user_id), blocked=action == "block")
                self.json({"ok": True})
                return
            if self.command == "DELETE" and action is None:
                accounts.manage(int(user_id), deleting=True)
                self.json({"deleting": True}, 202)
                return
        raise Problem("Страница не найдена.", 404)

    def serve_media(self, row):
        path = storage.directory(row) / row["media"]
        try:
            stream = path.open("rb")
        except FileNotFoundError:
            raise Problem("Файл записи удалён.", 404) from None
        with stream:
            stream.seek(0, 2)
            size = stream.tell()
            first, last = 0, size - 1
            status, headers = 200, {"Accept_Ranges": "bytes"}
            range_header = self.headers.get("Range") if self.command == "GET" else None
            if range_header:
                matched = re.fullmatch(r"bytes=([0-9]{0,15})-([0-9]{0,15})", range_header)
                if matched:
                    start, end = matched.groups()
                    if start:
                        first = int(start)
                        last = min(last, int(end)) if end else last
                    elif end:
                        first = max(0, size - int(end))
                if not matched or not (start or end) or first > last:
                    self.headers_for(416, "text/plain", 0, Content_Range=f"bytes */{size}")
                    return
                status = 206
                headers["Content_Range"] = f"bytes {first}-{last}/{size}"
            remaining = last - first + 1
            mime = "video/mp4" if path.suffix == ".mp4" else "audio/mp4"
            self.headers_for(status, mime, remaining, **headers)
            if self.command == "GET":
                stream.seek(first)
                while remaining:
                    block = stream.read(min(media.BLOCK, remaining))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)

    def route(self):
        host = self.headers.get("Host", "").lower()
        try:
            hostname = urlsplit("//" + host).hostname or ""
        except ValueError:
            hostname = ""
        if ":" in hostname:
            hostname = f"[{hostname}]"
        if hostname not in config.HOSTS:
            raise Problem("Адрес службы отсутствует в SCRIBE_HOSTS.", 403)
        path = urlsplit(self.path).path
        reading = self.command in {"GET", "HEAD"}
        if not reading and self.headers.get("X-Scribe-Request") != "1":
            raise Problem("Запрос должен исходить из приложения.", 403)
        if reading and path in STATIC:
            name, content_type = STATIC[path]
            self.reply((WEB / name).read_bytes(), content_type)
            return
        if reading and path == "/health":
            self.json({"status": "ok"})
            return
        token = self.session_token()
        if path == "/api/session":
            if reading:
                self.json({"user": accounts.session(token), "policy": accounts.policy(), "version": __version__})
                return
            if self.command == "POST":
                self.signed_in(accounts.login(self.json_object()))
                return
            if self.command == "DELETE":
                accounts.logout(token)
                self.json({"user": None}, Set_Cookie=self.session_cookie(""))
                return
        if self.command == "POST" and path == "/api/register":
            self.signed_in(accounts.register(self.json_object()), 201)
            return
        actor = accounts.session(token)
        if not actor:
            raise Problem("Войдите, чтобы продолжить.", 401)
        if self.command == "POST" and path == "/api/password":
            self.signed_in(accounts.change_password(actor, self.json_object()))
            return
        if actor["must_change"]:
            raise Problem("Для продолжения смените начальный пароль.", 403)
        if self.command == "POST" and path == "/api/profile/theme":
            accounts.set_theme(actor["id"], self.json_body("theme", 5))
            self.json({"ok": True})
            return
        if self.command == "DELETE" and path == "/api/profile/records":
            self.json({"deleted": storage.purge_library(actor["id"])})
            return
        if path.startswith("/api/admin/"):
            self.admin_route(path, actor, reading)
            return
        if reading and path == "/api/settings":
            self.json({"extensions": sorted(config.EXTENSIONS), "max_bytes": config.MAX_BYTES,
                       "chat_enabled": config.CHAT_ENABLED})
            return
        if reading and path == "/api/records":
            self.json(storage.history(actor))
            return
        if self.command == "POST" and path == "/api/records/upload":
            self.upload(actor)
            return
        if self.command == "POST" and path == "/api/records/url":
            url = self.json_body("url", 4096)
            parts = media.url_parts(url)
            name = media.filename(unquote(parts.path)) or parts.hostname
            self.json(storage.public(storage.create(actor["id"], name, "", url=url)), 202)
            return
        match = RECORD_ROUTE.fullmatch(path)
        if match:
            record_id, action = match.groups()
            self.record_route(record_id, action, reading, actor)
            return
        raise Problem("Страница не найдена.", 404)

    def record_route(self, record_id, action, reading, actor):
        if self.command == "DELETE" and action is None:
            storage.purge(record_id, actor)
            self.json({"deleted": True})
            return
        row = storage.get(record_id, actor)
        if reading and action is None:
            self.json(storage.public(row))
        elif self.command == "POST" and action == "start":
            storage.enqueue(record_id)
            self.json(storage.public(storage.get(record_id)), 202)
        elif self.command == "POST" and action == "stop":
            storage.request_stop(record_id)
            self.json(storage.public(storage.get(record_id)), 202)
        elif self.command == "POST" and action == "rename":
            storage.rename(record_id, self.json_body("name", 255))
            self.json(storage.public(storage.get(record_id)))
        elif self.command == "POST" and action == "chat/stop":
            storage.request_chat_stop(record_id)
            self.json(storage.public(storage.get(record_id)), 202)
        elif self.command == "DELETE" and action and action.startswith("chat/") and action[5:].isdigit():
            storage.delete_message(record_id, int(action[5:]))
            self.json(storage.public(storage.get(record_id)))
        elif reading and action == "media" and row["status"] == "done":
            self.serve_media(row)
        elif reading and action == "result" and row["status"] == "done":
            path = storage.directory(row) / "result.json"
            self.reply(path.read_bytes(), "application/json; charset=utf-8")
        elif reading and action == "chat" and row["status"] == "done":
            self.json(storage.messages(record_id))
        elif self.command == "POST" and action == "chat" and config.CHAT_ENABLED:
            storage.enqueue_chat(record_id, self.json_body("prompt", 600))
            self.json(storage.public(storage.get(record_id)), 202)
        else:
            raise Problem("Операция недоступна для этой записи.", 404)

    def dispatch(self):
        self.response_started = False
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except (socket.timeout, Problem, FileNotFoundError) as exc:
            status, error = 404, "Файл не найден."
            if isinstance(exc, socket.timeout):
                status, error = 408, "Истекло время ожидания данных."
            if isinstance(exc, Problem):
                status, error = exc.status, str(exc)
            if not self.response_started:
                self.json({"error": error}, status)
        except Exception:
            LOG.exception("Request failed")
            if not self.response_started:
                self.json({"error": "Ошибка службы."}, 500)

    do_GET = do_HEAD = do_POST = do_DELETE = dispatch


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    storage.initialize()
    stop = worker.start()
    with ThreadingHTTPServer(("0.0.0.0", config.PORT), Handler) as server:
        signal.signal(signal.SIGTERM, lambda *_: Thread(target=server.shutdown, daemon=True).start())
        LOG.info("Scribe %s listening on port %s", __version__, config.PORT)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


if __name__ == "__main__":
    main()
