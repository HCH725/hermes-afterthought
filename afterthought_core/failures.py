"""Things that went wrong on their own: a cron job of the user, the checks of a pull request of theirs.

Found by the cron script, without a model. Each becomes an open point (points.py), so a run has to say what came of it. Hermes
may have told the user that a job failed, so a run is asked for the cause and the way out.

Often the runs die of the same thing, an empty account for example. Then no model can look into it, and code says plainly
what broke."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import JOB_SPEAK, JOB_THINK, gate, github, profiles
from .settings import Settings
from .store import Store

REFS = ("cron:", "github:")
DETAIL = 800


@dataclass(frozen=True)
class Failure:
    ref: str
    key: str  # stays the same for as long as the same thing is wrong
    name: str
    detail: str
    text: str
    since: float


def _same(detail: str) -> str:
    """An error without what differs from one time to the next."""
    return re.sub(r"\d+", "", detail)[:200]


def _jobs(home: Path) -> list[dict[str, Any]]:
    try:
        found = json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    found = found.get("jobs") if isinstance(found, dict) else found
    return [j for j in found or [] if isinstance(j, dict) and j.get("id")]


def _homes(cfg: Settings, home: Path) -> list[profiles.Profile]:
    return [profiles.Profile("", home), *profiles.others(cfg, home)]


def job_name(cfg: Settings, home: Path, ref: str) -> str:
    key = ref.removeprefix("cron:")
    return next((str(j.get("name")) for p in _homes(cfg, home) for j in _jobs(p.home) if p.key(j["id"]) == key), "cron")


def of_jobs(cfg: Settings, home: Path) -> list[Failure]:
    """Jobs whose last run failed, or whose result did not arrive. One that has run well since is not among them."""
    found = []
    for profile in _homes(cfg, home):
        for job in _jobs(profile.home):
            lost = job.get("last_status") == "delivery_failed"
            detail = str((job.get("last_delivery_error") if lost else job.get("last_error")) or "").strip()
            if job.get("name") in (JOB_THINK, JOB_SPEAK) or not detail:
                continue
            try:
                at = datetime.fromisoformat(str(job.get("last_run_at")))
            except ValueError:
                continue
            what = "ran, but its result did not reach the user" if lost else "failed"
            model = " ".join(str(job[k]) for k in ("provider", "model") if job.get(k))
            ref = f"cron:{profile.key(job['id'])}"
            found.append(Failure(
                ref, f"{ref} {_same(detail)}", str(job.get("name")), detail[:DETAIL],
                f"The cron job \"{job.get('name')}\" ({job.get('schedule_display') or 'once'}{f', model {model}' if model else ''}) {what}, last on {at:%Y-%m-%d %H:%M}: {detail[:DETAIL]}",
                at.timestamp(),
            ))
    return found


def of_pulls(cfg: Settings, now: float) -> list[Failure]:
    return [
        Failure(f"github:{p['ref']}", f"github:{p['ref']} {' '.join(sorted(p['failed']))}", p["ref"], ", ".join(p["failed"]),
                f"The user's pull request {p['ref']} \"{p['title']}\" has failed checks: {', '.join(p['failed'])}", now)
        for p in github.failed_pulls(cfg.gh_config_dir)
    ]


def check(store: Store, home: Path, cfg: Settings, now: float) -> None:
    """Bring the open points in line with what is wrong right now. What was wrong before the first look stays out."""
    known: dict[str, dict[str, Any]] = store.get("failures", {})
    found = of_jobs(cfg, home) if cfg.failed_jobs else []
    looked = {"cron:"} if cfg.failed_jobs else set()
    kept: dict[str, dict[str, Any]] = {}
    try:
        if cfg.failed_pulls and github.installed():
            found += of_pulls(cfg, now)
            looked.add("github:")
        store.set("github_error", "")
    except github.TROUBLE as exc:  # nothing is known about the pull requests this time
        store.set("github_error", str(exc)[:200])
        kept = {k: v for k, v in known.items() if k.startswith("github:")}
    old = set(store.get("failures_looked", []))
    for f in found:
        entry = known.get(f.key) or {"since": min(f.since, now), "point": 0}
        if f.key.partition(":")[0] + ":" not in old:  # was broken before anybody asked to look
            entry["point"] = -1
        if not entry["point"] and now - entry["since"] >= cfg.failure_minutes * 60 - 45:
            entry["point"] = store.add_point(f.ref, f.text, now)
        kept[f.key] = entry
    for key, entry in known.items():
        if key not in kept and entry["point"] > 0:
            now_else = any(k.split(" ")[0] == key.split(" ")[0] for k in kept)
            why = "it fails for another reason now" if now_else else "it works again"
            store.write("UPDATE points SET outcome='settled', reason=?, decided=? WHERE id=? AND outcome=''", why, now, entry["point"])
    store.set("failures", kept)
    store.set("failures_looked", sorted(old | looked))
    _say_it_plainly(store, home, cfg, {kept[f.key]["point"]: f for f in found}, now)


def _say_it_plainly(store: Store, home: Path, cfg: Settings, found: dict[int, Failure], now: float) -> None:
    """When the last run died too, write the note without a model: names and the error, in any language the same."""
    think = next((j for j in _jobs(home) if j.get("name") == JOB_THINK), {})
    if think.get("last_status") != "error" or "heads_up" not in cfg.note_kinds:
        return
    died = datetime.fromisoformat(str(think["last_run_at"])).timestamp()
    groups: dict[str, list[tuple[dict[str, Any], Failure]]] = {}
    for point in store.open_points():
        if point["id"] in found and point["created"] < died:
            groups.setdefault(_same(found[point["id"]].detail), []).append((point, found[point["id"]]))
    muted = [m.lower() for m in store.get("muted", [])]
    told = {_same(n["text"].partition("\n")[2]): n["id"] for n in store.notes(now - 86400) if n["run_id"] == gate.BY_CODE}
    for same in groups.values():
        names, first = ", ".join(dict.fromkeys(f.name for _, f in same)), same[0][1]
        text = f"❌ {names}\n{first.detail}"[: cfg.note_length]
        if any(m in text.lower() for m in muted):
            continue
        number = told.get(_same(text.partition("\n")[2])) or store.write(
            """INSERT INTO notes (kind, text, why_now, source, topic, run_id, state, created, expires_at)
               VALUES ('heads_up',?,'written by code, the runs fail as well',?,?,?,'queued',?,?)""",
            text, first.ref, first.name, gate.BY_CODE, now, now + cfg.note_expires_hours * 3600,
        )
        for point, _ in same:
            store.write("UPDATE points SET outcome='note', reason=?, decided=? WHERE id=?", f"#{number}", now, point["id"])
