import http.client
import ipaddress
import json
import math
import socket
import ssl
import subprocess
import time
from email.message import Message
from urllib.parse import quote, unquote, urljoin, urlsplit

from . import config, process, storage
from .storage import Problem

BLOCK = 256 * 1024
DEMUXERS = "mov,matroska,avi,mp3,wav,flac,ogg,aac"
MIME_EXTENSIONS = {
    "video/mp4": "mp4", "video/quicktime": "mov", "video/webm": "webm",
    "video/x-matroska": "mkv", "video/x-msvideo": "avi", "audio/mpeg": "mp3",
    "audio/mp4": "m4a", "audio/wav": "wav", "audio/x-wav": "wav", "audio/flac": "flac",
    "audio/ogg": "ogg", "audio/opus": "opus", "audio/aac": "aac", "audio/webm": "webm",
}


def filename(value):
    base = value.replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(char for char in base if char.isprintable()).strip()[:255]


def extension(name):
    _, dot, ext = name.rpartition(".")
    return ext.lower() if dot else ""


def local_name(value):
    name = filename(value)
    if not name or extension(name) not in config.EXTENSIONS:
        raise Problem("Расширение файла отсутствует или запрещено.", 415)
    return name, extension(name)


def url_parts(value):
    if not value or len(value) > 4096 or any(char.isspace() or ord(char) < 32 for char in value):
        raise Problem("Укажите прямую ссылку на запись.")
    try:
        parts = urlsplit(value)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                or parts.port not in {None, 443 if parts.scheme == "https" else 80}
                or "\\" in parts.netloc or "%" in parts.hostname):
            raise ValueError
        parts.hostname.encode("idna")
    except (ValueError, UnicodeError):
        raise Problem("Поддерживаются общедоступные ссылки HTTP и HTTPS.") from None
    return parts


def public_addresses(host, port):
    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = []
    for _, _, _, _, sockaddr in answers:
        address = ipaddress.ip_address(sockaddr[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if not address.is_global or address.is_multicast or address.is_reserved:
            raise Problem("Ссылка должна вести на общедоступный сервер.")
        addresses.append(sockaddr[0])
    return list(dict.fromkeys(addresses))


def open_url(parts):
    host = parts.hostname.encode("idna").decode("ascii")
    tls = parts.scheme == "https"
    port = 443 if tls else 80
    addresses = public_addresses(host, port)
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if parts.query:
        path += "?" + quote(parts.query, safe="/?%:@!$&'()*+,;=-._~[]")
    error = OSError("No address found")
    for address in addresses:
        connection = http.client.HTTPConnection(host, port, timeout=15)
        try:
            connection.sock = socket.create_connection((address, port), timeout=15)
            if tls:
                connection.sock = ssl.create_default_context().wrap_socket(connection.sock, server_hostname=host)
            connection.request("GET", path, headers={"Accept-Encoding": "identity", "Connection": "close"})
            return connection, connection.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            connection.close()
            error = exc
    raise error


def remote_name(parts, headers, initial_name):
    disposition = Message()
    if headers.get("Content-Disposition"):
        disposition["Content-Disposition"] = headers["Content-Disposition"]
    names = [disposition.get_filename() or "", filename(unquote(parts.path)), initial_name]
    for candidate in names:
        candidate = filename(candidate)
        if extension(candidate) in config.EXTENSIONS:
            return candidate, extension(candidate)
    if any(extension(filename(value)) for value in names):
        raise Problem("Расширение файла по ссылке запрещено.", 415)
    media_type = headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    ext = MIME_EXTENSIONS.get(media_type)
    if ext not in config.EXTENSIONS:
        raise Problem("Не удалось определить разрешённый формат файла по ссылке.", 415)
    return f"{next((filename(name) for name in names if filename(name)), 'Запись')}.{ext}", ext


def copy_body(reader, path, total, report, deadline=None):
    if total is not None and not 0 < total <= config.MAX_BYTES:
        raise Problem("Файл пуст или превышает допустимый размер.", 413)
    size = 0
    next_report = 0
    with path.open("wb") as target:
        while total is None or size < total:
            if deadline and time.monotonic() > deadline:
                raise Problem("Истекло время загрузки.")
            count = BLOCK if total is None else min(BLOCK, total - size)
            block = reader(count)
            if not block:
                break
            size += len(block)
            if size > config.MAX_BYTES:
                raise Problem("Файл превышает допустимый размер.", 413)
            target.write(block)
            if time.monotonic() >= next_report:
                report(size, total)
                next_report = time.monotonic() + 0.4
    if not size or (total is not None and size != total):
        raise Problem("Файл пуст или загрузка прервалась.")
    return size


def store_upload(row, reader, total, deadline):
    record_id = row["id"]
    folder = storage.directory(row)
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / "upload.part"

    def report(size, expected):
        percent = min(99, size * 100 // expected) if expected else None
        storage.update(record_id, size=size, percent=percent)

    try:
        size = copy_body(reader, temporary, total, report, deadline)
        temporary.replace(storage.source(row))
    finally:
        temporary.unlink(missing_ok=True)
    storage.update(record_id, size=size, total=size, status="ready", percent=100,
                   phase="Файл загружен", source_url=None)


def download(row):
    value = row["source_url"]
    deadline = time.monotonic() + 7200
    for _ in range(6):
        parts = url_parts(value)
        connection, response = open_url(parts)
        try:
            if response.status in {301, 302, 303, 307, 308} and response.getheader("Location"):
                value = urljoin(value, response.getheader("Location"))
                continue
            if response.status != 200:
                raise Problem(f"Сервер записи вернул код {response.status}.")
            name, ext = remote_name(parts, response.headers, row["name"])
            length = response.getheader("Content-Length")
            total = None if response.chunked or length is None else int(length)
            storage.update(row["id"], name=name, extension=ext, total=total)
            store_upload(storage.get(row["id"]), response.read1, total, deadline)
            return
        finally:
            response.close()
            connection.close()
    raise Problem("Слишком много перенаправлений.")


def run_media(command, timeout, check_cancelled):
    try:
        return process.run(command, check_cancelled, timeout=timeout, capture_output=True)
    except subprocess.TimeoutExpired:
        raise Problem("Подготовка записи заняла слишком много времени.") from None
    except subprocess.CalledProcessError:
        raise Problem("Файл повреждён или его формат не поддерживается.") from None


def prepare(row, progress, check_cancelled):
    original = storage.source(row)
    folder = storage.directory(row)
    safe_input = ["-protocol_whitelist", "file", "-format_whitelist", DEMUXERS]
    probe = json.loads(run_media(
        ["ffprobe", "-v", "error", *safe_input, "-show_streams", "-show_format", "-of", "json", str(original)],
        60, check_cancelled,
    ))
    streams = probe.get("streams", [])
    if not any(item.get("codec_type") == "audio" for item in streams):
        raise Problem("В файле отсутствует звуковая дорожка.")
    duration = probe.get("format", {}).get("duration")
    if duration not in (None, "N/A") and float(duration) > config.MAX_SECONDS:
        raise Problem("Длительность записи превышает допустимый предел.")

    video = any(item.get("codec_type") == "video" and not item.get("disposition", {}).get("attached_pic")
                for item in streams)
    playable = folder / ("play.mp4" if video else "play.m4a")
    tracks = ["-map", "0:V:0", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
              "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p"] if video else ["-vn"]
    ffmpeg = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
    run_media([
        *ffmpeg, *safe_input, "-threads", str(config.THREADS), "-i", str(original),
        *tracks, "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1", "-c:a", "aac",
        "-b:a", "128k", "-movflags", "+faststart", "-threads", str(config.THREADS),
        "-t", str(config.MAX_SECONDS + 1), str(playable),
    ], max(900, config.MAX_SECONDS * 3), check_cancelled)
    progress("Подготовка звуковой дорожки", 12)
    wav = folder / "work.wav"
    run_media([
        *ffmpeg, "-protocol_whitelist", "file", "-f", "mov", "-i", str(playable), "-vn",
        "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav),
    ], max(300, config.MAX_SECONDS), check_cancelled)
    import wave
    with wave.open(str(wav), "rb") as audio:
        seconds = audio.getnframes() / audio.getframerate()
    if not math.isfinite(seconds) or seconds <= 0:
        raise Problem("Звуковая дорожка пуста.")
    if seconds > config.MAX_SECONDS + 0.1:
        raise Problem("Длительность записи превышает допустимый предел.")
    return playable.name, seconds
