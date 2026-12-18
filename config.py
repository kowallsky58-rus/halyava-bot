import os
from urllib.parse import urlsplit
from pathlib import Path
from dataclasses import dataclass

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Config:
    token: str
    channel: int | str
    vision_key: str
    admin_id: int
    openai_base_url: str = "https://openai.com"
    vision_model: str = "gpt-4o-mini"

    max_bot_token: str = ""
    max_channel_id: str = ""
    max_api_base_url: str = "https://platform-api2.max.ru"
    max_ssl_verify: bool = True
    max_bot_name: str = "se14899999_bot"

    @classmethod
    def load(cls):
        load_dotenv(ROOT / ".env")
        token = os.getenv("BOT_TOKEN", "").strip()
        channel = os.getenv("CHANNEL_ID", "").strip()
        if not token or not (channel.startswith("@") and len(channel) > 1
                             or channel.startswith("-100") and channel[4:].isdigit()):
            raise SystemExit("Проверь BOT_TOKEN и CHANNEL_ID (@имя или -100…) в .env")
        admin = os.getenv("ADMIN_ID", "").strip()
        if not admin.isdecimal() or not 0 < int(admin) < 2**63:
            raise SystemExit("Укажи числовой Telegram ID администратора в ADMIN_ID")
        max_token = os.getenv("MAX_BOT_TOKEN", "").strip()
        base = os.getenv("MAX_API_BASE_URL", "").strip().rstrip("/") or cls.max_api_base_url
        verify = os.getenv("MAX_SSL_VERIFY", "").strip().lower() or "true"
        if max_token:
            parsed = urlsplit(base)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                    or parsed.query or parsed.fragment):
                raise SystemExit("MAX_API_BASE_URL должен быть HTTPS-адресом без логина и параметров")
            if verify not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
                raise SystemExit("Укажи MAX_SSL_VERIFY=true или false")
        return cls(token, channel if channel.startswith("@") else int(channel),
                   os.getenv("OPENAI_API_KEY", "").strip(), int(admin),
                   os.getenv("OPENAI_BASE_URL", "").strip() or cls.openai_base_url,
                   os.getenv("VISION_MODEL", "").strip() or cls.vision_model,
                   max_token, os.getenv("MAX_CHANNEL_ID", "").strip(),
                   base, verify not in {"false", "0", "no", "off"},
                   os.getenv("MAX_BOT_NAME", cls.max_bot_name).strip().lstrip("@") or cls.max_bot_name)
