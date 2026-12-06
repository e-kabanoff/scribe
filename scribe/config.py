import os
import re
from pathlib import Path


def positive_int(name, default):
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


DATA = Path(os.getenv("SCRIBE_DATA", "data")).resolve()
MODELS = Path(os.getenv("SCRIBE_MODELS", str(DATA / "models"))).resolve()
PORT = positive_int("PORT", 8080)
HOSTS = {host.strip().lower() for host in os.getenv(
    "SCRIBE_HOSTS", "localhost,127.0.0.1,[::1]"
).split(",")} | {"127.0.0.1"}
EXTENSIONS = frozenset(
    item.strip().lower().lstrip(".")
    for item in os.getenv(
        "ALLOWED_EXTENSIONS", "mp4,m4v,mov,mkv,webm,avi,mp3,m4a,wav,flac,ogg,oga,opus,aac"
    ).split(",")
    if item.strip()
)
if not EXTENSIONS or any(not re.fullmatch(r"[a-z0-9]{1,12}", ext) for ext in EXTENSIONS):
    raise ValueError("Invalid ALLOWED_EXTENSIONS")
MAX_BYTES = positive_int("MAX_UPLOAD_MB", 2048) * 1024**2
MAX_SECONDS = positive_int("MAX_DURATION_MIN", 180) * 60
THREADS = positive_int("MODEL_THREADS", 4)
CHAT_ENABLED = os.getenv("CHAT_ENABLED", "false").lower() in {"1", "true", "yes"}
CHAT_MODEL = os.getenv("CHAT_MODEL", "qwen2.5:7b")
OLLAMA = "http://ollama:11434"
INITIAL_ADMIN_PASSWORD = os.getenv("SCRIBE_INITIAL_ADMIN_PASSWORD", "admin")
if not 1 <= len(INITIAL_ADMIN_PASSWORD) <= 256:
    raise ValueError("Invalid SCRIBE_INITIAL_ADMIN_PASSWORD length")
