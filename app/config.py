import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def parse_admin_ids(raw: str) -> set[int]:
    result = set()
    for part in raw.split(","):
        part = part.strip()
        if part:
            result.add(int(part))
    return result


@dataclass(frozen=True)
class Settings:
    bot_token: str = os.getenv("BOT_TOKEN", "")
    admin_ids: set[int] = None
    database_path: str = os.getenv("DATABASE_PATH", "data/bot.sqlite3")


settings = Settings(admin_ids=parse_admin_ids(os.getenv("ADMIN_IDS", "")))
