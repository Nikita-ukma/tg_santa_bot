import hashlib
import os
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from dotenv import load_dotenv

load_dotenv()


def _parse_ids(raw: str) -> frozenset[int]:
    return frozenset(int(x) for x in raw.replace(" ", "").split(",") if x)


def normalize_db_url(url: str) -> str:
    """Render/Neon дають postgres://... — переводимо на драйвер asyncpg."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            url = "postgresql+asyncpg://" + url[len(prefix):]
            break
    if url.startswith("postgresql+asyncpg://"):
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query))
        # asyncpg не розуміє sslmode/channel_binding
        sslmode = query.pop("sslmode", None)
        query.pop("channel_binding", None)
        if sslmode and sslmode != "disable":
            query["ssl"] = "require"
        url = urlunsplit(parts._replace(query=urlencode(query)))
    return url


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_ids: frozenset[int]
    database_url: str
    max_participants: int
    webhook_base: str | None
    webhook_secret: str
    port: int
    event_info: str

    @property
    def webhook_path(self) -> str:
        return "/webhook"

    @property
    def webhook_url(self) -> str | None:
        if not self.webhook_base:
            return None
        return self.webhook_base.rstrip("/") + self.webhook_path


def load_config() -> Config:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN не задано")

    # Telegram дозволяє в secret_token лише [A-Za-z0-9_-], тому хешуємо
    raw_secret = os.getenv("WEBHOOK_SECRET", "") + token
    secret = hashlib.sha256(raw_secret.encode()).hexdigest()

    return Config(
        bot_token=token,
        admin_ids=_parse_ids(os.getenv("ADMIN_IDS", "")),
        database_url=normalize_db_url(
            os.getenv("DATABASE_URL", "sqlite+aiosqlite:///santa.db")
        ),
        max_participants=int(os.getenv("MAX_PARTICIPANTS", "62")),
        # RENDER_EXTERNAL_URL Render виставляє автоматично
        webhook_base=os.getenv("WEBHOOK_URL") or os.getenv("RENDER_EXTERNAL_URL"),
        webhook_secret=secret,
        port=int(os.getenv("PORT", "8080")),
        event_info=os.getenv("EVENT_INFO", "").replace("\\n", "\n").strip(),
    )
