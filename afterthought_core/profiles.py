"""Other Hermes profiles on this machine that the user wants followed up too.

What comes from one of them carries its name: the chat work/<id>, the thought work/12, the memory of work. The profile
Afterthought runs in keeps plain names, so nothing stored has to change. Trouble in another profile never stops a run."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from itertools import chain, zip_longest
from pathlib import Path
from typing import Any, Callable

from . import chats
from .settings import Settings

NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")  # what Hermes accepts. Also keeps a name from leaving the profiles folder


@dataclass(frozen=True)
class Profile:
    name: str  # "" for the one Afterthought runs in
    home: Path

    def key(self, number: Any) -> Any:
        return f"{self.name}/{number}" if self.name else number


def root(home: Path) -> Path:
    """The home of the default profile. The others live in its profiles folder."""
    return home.parent.parent if home.parent.name == "profiles" else home


def own_name(home: Path) -> str:
    return "default" if root(home) == home else home.name


def others(cfg: Settings, home: Path) -> list[Profile]:
    found = {}
    for name in map(str.lower, cfg.extra_profiles):
        place = root(home) if name == "default" else root(home) / "profiles" / name
        if NAME.fullmatch(name) and name != own_name(home) and place.is_dir():
            found[name] = Profile(name, place)
    return list(found.values())


def missing(cfg: Settings, home: Path) -> list[str]:
    known = {p.name for p in others(cfg, home)} | {own_name(home)}
    return [name for name in cfg.extra_profiles if name.lower() not in known]


def named(ref: str) -> str:
    """The other profile a ref belongs to, or ""."""
    kind, _, rest = ref.partition(":")
    if kind == "memory":
        return rest
    return rest.partition("/")[0] if kind in ("chat", "thought", "cron") and "/" in rest else ""


def _locate(cfg: Settings, home: Path, key: str) -> tuple[Profile, str]:
    name, slash, session_id = key.partition("/")
    other = next((p for p in others(cfg, home) if slash and p.name == name), None)
    return (other, session_id) if other else (Profile("", home), key)


def _each(cfg: Settings, home: Path, ask: Callable[[Profile], Any]) -> list[Any]:
    """An answer from every profile, the own one first. Another one that has no chats or cannot be read is left out."""
    answers = [ask(Profile("", home))]
    for profile in others(cfg, home):
        if not (profile.home / "state.db").is_file():
            continue
        try:
            answers.append(ask(profile))
        except Exception:  # noqa: S112 - status shows it, see reach()
            continue
    return answers


# -- chats of all profiles, see chats.py --------------------------------------


def finished(cfg: Settings, home: Path, seen: dict[str, int], now: float, limit: int = 0) -> list[chats.Chat]:
    def ask(p: Profile) -> list[chats.Chat]:
        start = p.key("")
        mine = {k.removeprefix(start): v for k, v in seen.items() if k.startswith(start)} if p.name else seen
        found = chats.finished(p.home / "state.db", mine, cfg, now, limit)
        return [replace(c, session_id=p.key(c.session_id), profile=p.name) for c in found]

    found = sorted(chain(*_each(cfg, home, ask)), key=lambda c: -c.last_at)
    return found[: limit or cfg.chats_per_run]


def spoken(cfg: Settings, home: Path, since: float) -> bool:
    """Whether the user wrote in any profile since then. One that cannot be read does not stop the answer."""
    for p in [Profile("", home), *others(cfg, home)]:
        db = p.home / "state.db"
        if not db.is_file():
            continue
        try:
            if chats.spoken(db, cfg.skip_sources, since):
                return True
        except Exception:  # noqa: S112 - a profile that cannot be read has no word for this
            continue
    return False


def recent(cfg: Settings, home: Path, since: float, now: float) -> tuple[list[chats.Chat], list[dict[str, Any]]]:
    """Chats the user took part in since then, newest first, and what was read of every profile.

    coverage names each profile this plugin is set to read: how many of its chats are in the list, and why none
    could be read. A missing profile is said out loud instead of passing for an empty one.
    """
    found: list[chats.Chat] = []
    coverage: list[dict[str, Any]] = []
    for p in [Profile("", home), *others(cfg, home)]:
        entry: dict[str, Any] = {"profile": p.name or own_name(home)}
        db = p.home / "state.db"
        if not db.is_file():
            coverage.append(entry | {"status": "no chats yet"})
            continue
        try:
            got = chats.recent(db, cfg.skip_sources, since, now)
        except Exception as exc:  # a profile that cannot be read gets its own line
            coverage.append(entry | {"status": f"could not be read: {type(exc).__name__}"})
            continue
        found += [replace(c, session_id=p.key(c.session_id), profile=p.name) for c in got]
        coverage.append(entry | {"chats": len(got)})
    found.sort(key=lambda c: -c.last_at)
    kept = found[: cfg.chats_per_run]
    for entry in coverage:
        if "chats" in entry:
            shown = sum(1 for c in kept if (c.profile or own_name(home)) == entry["profile"])
            if entry["chats"] > shown:
                entry["left_out"] = entry["chats"] - shown
            entry["chats"] = shown
    coverage += [{"profile": name, "status": "no such profile"} for name in missing(cfg, home)]
    return kept, coverage


def search(cfg: Settings, home: Path, query: str, *, newest: bool, by_user: bool) -> list[dict[str, Any]]:
    """The best matches of each profile in turn: their ranks cannot be compared."""
    def ask(p: Profile) -> list[dict[str, Any]]:
        found = chats.search(p.home, query, cfg.skip_sources, newest=newest, by_user=by_user)
        return [{**c, "session_id": p.key(c["session_id"]), "profile": p.name} for c in found]

    answers = _each(cfg, home, ask)
    merged = [c for turn in zip_longest(*answers) for c in turn if c]
    return (sorted(merged, key=lambda c: -c["at"]) if newest else merged)[: chats.HITS]


def read(cfg: Settings, home: Path, key: str, about: str = "") -> chats.Chat | None:
    profile, session_id = _locate(cfg, home, key)
    chat = chats.read(profile.home / "state.db", session_id, cfg.skip_sources, about)
    return replace(chat, session_id=key, profile=profile.name) if chat else None


def title(cfg: Settings, home: Path, key: str) -> str:
    profile, session_id = _locate(cfg, home, key)
    try:
        return chats.title(profile.home / "state.db", session_id)
    except Exception:  # a missing label is no reason to keep a note back
        if not profile.name:
            raise
        return ""


def recent_titles(cfg: Settings, home: Path, now: float) -> list[str]:
    def ask(p: Profile) -> list[tuple[float, str]]:
        found = chats.recent_titles(p.home / "state.db", cfg.skip_sources, now)
        return [(at, f"{t} (profile {p.name})" if p.name else t) for t, at in found]

    return [t for _, t in sorted(chain(*_each(cfg, home, ask)), key=lambda x: -x[0])][:30]


def last_user_activity(cfg: Settings, home: Path, now: float) -> float:
    return max(_each(cfg, home, lambda p: chats.last_user_activity(p.home / "state.db", cfg.skip_sources, now)))


def reach(cfg: Settings, profile: Profile) -> str:
    """What status says about the chats of another profile."""
    db = profile.home / "state.db"
    if not db.is_file():
        return "no chats yet"
    try:
        return f"{chats.count(db, cfg.skip_sources)} chats"
    except Exception as exc:
        return f"its chats cannot be read: {exc}"
