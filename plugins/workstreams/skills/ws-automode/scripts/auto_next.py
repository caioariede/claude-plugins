#!/usr/bin/env python3
"""ws-automode - pick the next unattended step, deterministically.

Wraps the ws-next engine for an unattended run. Run state is
derived from the store relative to --since: units parked since
then (and everything stacked on or needing them) are skipped, and
units created since then count toward --max-new-units.

Usage: auto_next.py [ws-id] --since <ts> --repo <org/repo>
                    [--max-new-units N]
Exit 2 with a machine-readable first stderr line when the
workstream cannot be resolved or the arguments are bad.
"""

from __future__ import annotations

import dataclasses
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

_SKILLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_SKILLS / "ws" / "scripts"))
sys.path.insert(0, str(_SKILLS / "ws-resume" / "scripts"))
sys.path.insert(0, str(_SKILLS / "ws-next" / "scripts"))
import ws_store as S   # noqa: E402

ON = "automode=on"
SHIPPED = "automode=shipped"
PARKED_PREFIX = "automode parked"
_TS_FORMATS = ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%MZ")


@dataclass
class Base:
    slug: str
    branch: str
    stacked_on: Optional[str] = None


@dataclass
class AutoStep:
    kind: str                         # move|start|propose|idle
    unit: Optional[str] = None        # unit or planned slug
    rule: Optional[str] = None        # restack|finish|resume
    what: str = ""                    # planned text (start)
    decision: Optional[S.Decision] = None
    parked: List[Tuple[str, str]] = field(default_factory=list)
    other_repo: List[str] = field(default_factory=list)
    waiting: List[str] = field(default_factory=list)
    bases: List[Base] = field(default_factory=list)
    cap_reached: bool = False
    ws_id: str = ""                   # resolved workstream id


def parse_ts(ts: str) -> Optional[datetime]:
    for fmt in _TS_FORMATS:
        try:
            parsed = datetime.strptime(ts.strip(), fmt)
        except ValueError:
            continue
        return parsed.replace(tzinfo=timezone.utc)
    return None


def _payloads_since(u: S.Unit, kind: str,
                    since: datetime) -> List[str]:
    out = []
    for ts, k, payload in u.log:
        t = parse_ts(ts)
        if k == kind and t is not None and t >= since:
            out.append(payload)
    return out


def parked_reason(u: S.Unit, since: datetime) -> Optional[str]:
    for payload in reversed(_payloads_since(u, "note", since)):
        if payload.startswith(PARKED_PREFIX):
            reason = payload[len(PARKED_PREFIX):].lstrip(":").strip()
            return reason or "parked"
    return None


def has_decision(u: S.Unit, text: str) -> bool:
    return any(k == "decision" and p.strip() == text
               for _ts, k, p in u.log)


def started_since(ws: S.Workstream, since: datetime) -> List[str]:
    return [u.slug for u in ws.units
            if _payloads_since(u, "created", since)]


def _slug_for(target: str, by_branch: Dict[str, S.Unit]) -> str:
    # A base may be recorded as a branch or as a unit id; a
    # follow-up target `<unit>:F<n>` names its owning unit.
    if target in by_branch:
        return by_branch[target].slug
    m = re.match(r"^(.*):F\d+$", target)
    return S._slug_of(m.group(1) if m else target)


def _dep_slugs(u: S.Unit, ws: S.Workstream,
               by_branch: Dict[str, S.Unit]) -> Set[str]:
    targets = [n.target for n in S.unit_needs(u, ws)]
    targets += [b for b in (S.recorded_base(u), u.stacked_on) if b]
    return {_slug_for(t, by_branch) for t in targets}


def skipped_closure(ws: S.Workstream, parked: Set[str]) -> Set[str]:
    """Parked units plus every unit stacked on or needing one,
    transitively."""
    by_branch = {u.branch: u for u in ws.units if u.branch}
    deps = {u.slug: _dep_slugs(u, ws, by_branch) for u in ws.units}
    skipped = set(parked)
    grew = True
    while grew:
        grew = False
        for slug, ds in deps.items():
            if slug not in skipped and ds & skipped:
                skipped.add(slug)
                grew = True
    return skipped


def _in_repo(u: S.Unit, repo: str) -> bool:
    return (u.repo or "").lower() == repo.lower()


def _waiting(units: List[S.Unit], repo: str) -> List[str]:
    out = []
    for u in units:
        if not _in_repo(u, repo) or not u.unit_complete:
            continue
        state = S.pr_state(u.pr)
        if state == "OPEN":
            out.append(f"{u.slug}  pr=#{u.pr.number}")
        elif state != "MERGED" and has_decision(u, SHIPPED):
            out.append(u.slug)
    return out


def _bases(ws: S.Workstream, repo: str,
           skipped: Set[str]) -> List[Base]:
    """Code-complete units a new unit may stack on: open PR or no
    PR at all."""
    by_branch = {u.branch: u for u in ws.units if u.branch}
    picked = [u for u in ws.units
              if not u.dropped and u.slug not in skipped
              and _in_repo(u, repo) and u.branch and u.unit_complete
              and S.pr_state(u.pr) in ("", "OPEN")]
    listed = {u.slug for u in picked}
    out = []
    for u in picked:
        base = S.recorded_base(u) or u.stacked_on
        on = _slug_for(base, by_branch) if base else None
        out.append(Base(u.slug, u.branch, on if on in listed else None))
    return out


def _needs_finish(u: S.Unit, phase: str) -> bool:
    if not has_decision(u, ON):
        return False
    owed_ship = (not has_decision(u, SHIPPED)
                 and S.pr_state(u.pr) != "MERGED")
    return phase != "done" or owed_ship


def _planned_startable(p: S.PlannedUnit, ws: S.Workstream,
                       by_slug: Dict[str, S.Unit],
                       skipped: Set[str]) -> bool:
    if p.slug in by_slug:
        return False
    if S.planned_unmet_needs(p, ws, by_slug):
        return False
    by_branch = {u.branch: u for u in ws.units if u.branch}
    targets = [t for t in [p.base, *p.needs] if t]
    return not ({_slug_for(t, by_branch) for t in targets} & skipped)


def decide(ws: S.Workstream, *, since: datetime, repo: str,
           max_new: int,
           phase_for: Callable[[S.Unit], str]) -> AutoStep:
    # Engine view; also derives every unit's status
    d = S.decide_next(ws, proposal_repo=repo, phase_for=phase_for)
    by_slug = {u.slug: u for u in ws.units}

    # Run state derived from the store
    parked = {u.slug: r for u in ws.units
              if (r := parked_reason(u, since))}
    skipped = skipped_closure(ws, set(parked))
    live = [u for u in ws.units if not u.dropped]
    eligible = {u.slug for u in live
                if _in_repo(u, repo) and u.slug not in skipped}
    step = AutoStep(
        kind="idle", decision=d,
        parked=sorted(parked.items()),
        other_repo=[u.slug for u in live if not _in_repo(u, repo)],
        waiting=_waiting(live, repo),
        bases=_bases(ws, repo, skipped),
        cap_reached=len(started_since(ws, since)) >= max_new,
        ws_id=ws.ws_id)
    moves = [m for m in d.moves if m.unit in eligible]

    # Restack unblocks everything stacked above it
    for m in moves:
        if m.rule == "restack":
            return dataclasses.replace(
                step, kind="move", unit=m.unit, rule="restack")

    # Code-complete units still owed a phase or a ship
    for u in ws.units:
        if (u.slug in eligible and u.status == "complete"
                and _needs_finish(u, phase_for(u))):
            return dataclasses.replace(
                step, kind="move", unit=u.slug, rule="finish")

    for m in moves:
        if m.rule == "resume":
            return dataclasses.replace(
                step, kind="move", unit=m.unit, rule="resume")

    # New units only below the per-run cap
    if step.cap_reached:
        return step
    for p in ws.planned:
        if _planned_startable(p, ws, by_slug, skipped):
            return dataclasses.replace(
                step, kind="start", unit=p.slug, what=p.what)
    # Material comes from the store, not the engine decision: a
    # triage-dropped decision carries none.
    proposable, covered, design = S._proposal_material(ws, by_slug)
    if S._has_proposal_source(ws, proposable):
        material = dataclasses.replace(
            d, proposable=proposable, covered=covered, design=design,
            active_focus=ws.active_focus, focus_queue=ws.focus_queued)
        return dataclasses.replace(step, kind="propose",
                                   decision=material)
    return step


def _proposal_blocks(d: S.Decision) -> str:
    import next as N
    # Only the proposal material; moves and headline stay out
    blocks = dataclasses.replace(
        d, command=None, unit=None, branch=None, moves=[],
        blocked=[], waiting=[], open_items=[], headline="",
        stackable=None)
    return N.render_decision(blocks)


def render(step: AutoStep) -> str:
    lines: List[str] = []
    if step.kind == "move":
        lines.append(f"move {step.unit} {step.rule}")
    elif step.kind == "start":
        lines += [f"start {step.unit}", f"What: {step.what}"]
    else:
        lines.append(step.kind)
    ws_line = [f"Workstream: {step.ws_id}"] if step.ws_id else []
    if step.kind != "propose":
        lines += ws_line

    # Proposal material and stack bases
    if step.kind == "propose" and step.decision is not None:
        blocks = _proposal_blocks(step.decision)
        if blocks:
            lines.append(blocks)
        lines.append("Bases:")
        for b in step.bases:
            tail = f"  stacked-on={b.stacked_on}" if b.stacked_on else ""
            lines.append(f"- {b.slug}  branch={b.branch}{tail}")
    if step.kind == "propose":
        lines += ws_line

    # Trailer for the final report
    if step.parked:
        lines.append("Parked:")
        lines += [f"- {slug} - {why}" for slug, why in step.parked]
    blocked = step.decision.blocked if step.decision else []
    if blocked:
        lines.append("Blocked:")
        lines += [f"- {b}" for b in blocked]
    if step.waiting:
        lines.append("Waiting:")
        lines += [f"- {w}" for w in step.waiting]
    if step.other_repo:
        lines.append("OtherRepo:")
        lines += [f"- {s}" for s in step.other_repo]
    if step.cap_reached:
        lines.append("Cap: reached")
    return "\n".join(lines)


def _store() -> Path:
    import os
    env = os.environ.get("WS_STORE")
    return Path(env) if env else S.store_root()


def main(argv: List[str]) -> int:
    import argparse
    import ws_cli as C
    import phase as P

    ap = argparse.ArgumentParser(prog="auto_next.py")
    ap.add_argument("ws_id", nargs="?", default="")
    ap.add_argument("--since", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--max-new-units", type=int, default=8)
    ns = ap.parse_args(argv)

    since = parse_ts(ns.since)
    if since is None:
        print(f"BAD_ARGS --since {ns.since!r} is not a UTC timestamp",
              file=sys.stderr)
        return 2

    store = _store()
    try:
        ws_id, _slug = C.resolve_args(store,
                                      [ns.ws_id] if ns.ws_id else [])
    except C.Pick as pick:
        print(str(pick), file=sys.stderr)
        return 2

    ws = S.load_workstream(store / ws_id)
    S.apply_pr_state(ws, C.gather_pr_state(ws, store))
    step = decide(ws, since=since, repo=ns.repo,
                  max_new=ns.max_new_units,
                  phase_for=P.phase_for_unit(store, ws))
    print(render(step))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
