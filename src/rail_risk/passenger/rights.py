"""What a passenger is entitled to when things go wrong, and who can help.

The words are in config/passenger_rights.yaml with the page each was read on. The help page and the
chat both use them.
"""

import re
from functools import lru_cache
from pathlib import Path

import yaml
from fastapi import FastAPI

RIGHTS = Path("config/passenger_rights.yaml")


@lru_cache(maxsize=1)
def _all() -> dict:
    return yaml.safe_load(RIGHTS.read_text())


def topics() -> list[dict]:
    said = _all()
    keys = ("id", "title", "text", "rule", "phone", "sms", "note")
    return [
        {**{k: t.get(k) for k in keys}, "url": said["sources"][t["source"]]} for t in said["topics"]
    ]


def about(text: str) -> dict | None:
    """The topic a question is about, if it is about one."""
    low = text.lower().replace("\u2019", "'")
    hit = next((i for i, t in enumerate(_all()["topics"]) if re.search(t["words"], low)), None)
    return None if hit is None else topics()[hit]


def add(app: FastAPI) -> None:
    @app.get("/api/help")
    def help_page() -> dict:
        said = _all()
        return {
            "edition": said["edition"],
            "checked": str(said["checked"]),
            "topics": topics(),
        }
