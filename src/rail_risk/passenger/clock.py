"""What time the passenger site thinks it is.

In replay mode a recorded day plays forward minute by minute from an anchor in real time, so every
worker process that shares the settings shows the same minute. In live mode it is the real time.
Nothing stamped after now() may be shown.
"""

import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")


def parse_utc(text: str) -> int:
    t = datetime.fromisoformat(text)
    return int((t if t.tzinfo else t.replace(tzinfo=UTC)).timestamp())


@dataclass(frozen=True)
class Clock:
    mode: str  # replay or live
    start: int = 0  # epoch seconds of the replayed day
    end: int = 0
    anchor: float = 0.0  # real time at which the replay was at `start`
    speed: float = 1.0
    loop: bool = True
    wall: Callable[[], float] = field(default=time.time, compare=False)

    def __post_init__(self) -> None:
        if self.mode not in ("replay", "live"):
            raise ValueError(f"clock mode must be replay or live, got {self.mode!r}")
        if self.mode == "replay" and self.end <= self.start:
            raise ValueError("a replay must end after it starts")
        if not 0 < self.speed <= 600:
            raise ValueError("replay speed must be above 0 and at most 600")

    def now(self) -> int:
        if self.mode == "live":
            return int(self.wall())
        gone = max(self.wall() - self.anchor, 0.0) * self.speed
        length = self.end - self.start
        gone = gone % length if self.loop else min(gone, length)
        return int(self.start + gone)

    def label(self) -> str | None:
        """The words every page must show in replay mode."""
        if self.mode == "live":
            return None
        d = datetime.fromtimestamp(self.now(), LONDON)
        return f"Replay of {d:%A} {d.day} {d:%B %Y}. These are not live train times."

    @staticmethod
    def from_env(env: dict | None = None) -> "Clock":
        """RAIL_CLOCK=live, or a replay with RAIL_REPLAY_START, _END (UTC) and _ANCHOR (epoch)."""
        e = os.environ if env is None else env
        if e.get("RAIL_CLOCK", "replay") == "live":
            return Clock("live")
        missing = [k for k in ("START", "END", "ANCHOR") if not e.get(f"RAIL_REPLAY_{k}")]
        if missing:
            raise ValueError("replay clock needs " + ", ".join(f"RAIL_REPLAY_{k}" for k in missing))
        return Clock(
            "replay",
            parse_utc(e["RAIL_REPLAY_START"]),
            parse_utc(e["RAIL_REPLAY_END"]),
            float(e["RAIL_REPLAY_ANCHOR"]),
            float(e.get("RAIL_REPLAY_SPEED", "1")),
            e.get("RAIL_REPLAY_LOOP", "1") == "1",
        )
