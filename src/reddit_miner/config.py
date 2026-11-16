"""Local configuration: data folder, author-hash salt, rate limit, chunk size."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

API_BASE_URL = "https://arctic-shift.photon-reddit.com"

DEFAULT_BOTS = [
    "AutoModerator", "RemindMeBot", "sneakpeekbot", "WikiSummarizerBot", "RepostSleuthBot",
    "SaveVideo", "savevideobot", "stabbot", "reddit-user-identifier", "B0tRank",
    "WhyNotCollegeBoard", "haikusbot", "Grammar-Bot-Elite", "exclaim_bot", "LuckyNumber-Bot",
    "converter-bot", "TotesMessenger", "ModeratelyHelpfulBot", "BotDefense", "AmputatorBot",
    "alphabet_order_bot", "of_patrol_bot", "SpambotSwatter", "VettedBot", "bot-sleuth-bot",
    "qualityvote2", "ClaudeAI-mod-bot", "nfl_gdt_bot", "anti-gif-bot", "timee_bot",
]

SUBREDDIT_RE = re.compile(r"^[A-Za-z0-9_]{2,21}$")


@dataclass
class Config:
    home: Path
    salt: str
    rate_limit_per_sec: float = 1.0
    max_retries: int = 5
    request_timeout_sec: float = 60.0
    chunk_tokens: int = 25000
    api_base_url: str = API_BASE_URL
    bots: list[str] = field(default_factory=lambda: list(DEFAULT_BOTS))
    language: str = "en"             # signals language used by build jobs started from the UI

    @property
    def db_path(self) -> Path:
        return self.home / "reddit_miner.db"

    @property
    def exports_dir(self) -> Path:
        return self.home / "exports"

    @property
    def bot_set(self) -> frozenset[str]:
        return frozenset(b.lower() for b in self.bots)


def pointer_file() -> Path:
    """Where the UI's "data folder" setting is remembered between starts."""
    return Path.home() / ".reddit-miner" / "data_folder.txt"


def home_dir() -> Path:
    """Data folder: REDDIT_MINER_HOME, else the folder chosen in Settings, else the current
    folder (for the packaged .exe: Documents/reddit-miner)."""
    if os.environ.get("REDDIT_MINER_HOME"):
        return Path(os.environ["REDDIT_MINER_HOME"])
    try:
        chosen = pointer_file().read_text(encoding="utf-8").strip()
        if chosen and Path(chosen).is_dir():
            return Path(chosen)
    except OSError:
        pass
    if getattr(sys, "frozen", False):   # the packaged program: a stable place, not the exe folder
        return Path.home() / "Documents" / "reddit-miner"
    return Path.cwd()


def set_data_folder(folder: Path) -> None:
    """Remember a data folder for the next start (existing data is not moved)."""
    folder.mkdir(parents=True, exist_ok=True)
    pointer_file().parent.mkdir(parents=True, exist_ok=True)
    pointer_file().write_text(str(folder.resolve()), encoding="utf-8")


def load_config(home: Path | None = None) -> Config:
    """Read config.yaml, creating it (with a fresh random salt) on first use."""
    home = Path(home) if home else home_dir()
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.yaml"
    data: dict = {}
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not data.get("salt"):
        data = {
            "salt": secrets.token_hex(16),
            "rate_limit_per_sec": data.get("rate_limit_per_sec", 1.0),
            "max_retries": data.get("max_retries", 5),
            "request_timeout_sec": data.get("request_timeout_sec", 60.0),
            "chunk_tokens": data.get("chunk_tokens", 25000),
            "api_base_url": data.get("api_base_url", API_BASE_URL),
            "bots": data.get("bots", list(DEFAULT_BOTS)),
            "language": data.get("language", "en"),
        }
        path.write_text(_HEADER + yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return Config(
        home=home,
        salt=str(data["salt"]),
        rate_limit_per_sec=float(data.get("rate_limit_per_sec", 1.0)),
        max_retries=int(data.get("max_retries", 5)),
        request_timeout_sec=float(data.get("request_timeout_sec", 60.0)),
        chunk_tokens=int(data.get("chunk_tokens", 25000)),
        api_base_url=str(data.get("api_base_url", API_BASE_URL)).rstrip("/"),
        bots=list(data.get("bots") or DEFAULT_BOTS),
        language=str(data.get("language") or "en"),
    )


_HEADER = (
    "# reddit-miner local settings. The salt anonymises author names;\n"
    "# changing it changes every author hash, so keep it for the life of a database.\n"
)


def update_config(home: Path, **changes) -> Config:
    """Change settings in config.yaml (only the given keys) and return the new config."""
    load_config(home)   # makes sure the file exists
    path = Path(home) / "config.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data.update(changes)
    path.write_text(_HEADER + yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return load_config(home)


def regenerate_salt(home: Path) -> Config:
    """New random salt. Authors fetched from now on get different hashes than before."""
    return update_config(home, salt=secrets.token_hex(16))


def parse_subreddit(value: str) -> str:
    """Accept 'r/Name', '/r/Name' or 'Name'; return the lower-case name."""
    name = value.strip()
    name = re.sub(r"^/?r/", "", name, flags=re.IGNORECASE).strip("/")
    if not SUBREDDIT_RE.match(name):
        raise ValueError(f"'{value}' is not a valid subreddit name (use e.g. r/Bookkeeping)")
    return name.lower()


def hash_author(name: str | None, salt: str) -> str | None:
    """Stable salted pseudonym like 'u_ab12cd'. Deleted/unknown authors give None."""
    if not name or name == "[deleted]":
        return None
    digest = hashlib.sha256(f"{salt}:{name.lower()}".encode("utf-8")).hexdigest()
    return "u_" + digest[:6]
