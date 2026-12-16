#!/usr/bin/env python3
"""ws-automode - append an automode marker to a unit's log.md.

Usage: mark.py <unit-id> on|shipped|critic-round|parked <reason...>

`on` and `shipped` are decisions written at most once per unit;
`parked` and `critic-round` are notes appended on every call,
because readers count only notes at or after the run's --since.
Exit 2 with a machine-readable first stderr token on bad input.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ws" / "scripts"))
import ws_store as S   # noqa: E402
import ws_cli as C     # noqa: E402

_DECISIONS = {"on": "automode=on", "shipped": "automode=shipped"}
CRITIC_ROUND = "automode critic round: stored critic.md"


class BadArgs(Exception):
    pass


def _store() -> Path:
    env = os.environ.get("WS_STORE")
    return Path(env) if env else S.store_root()


def _unit_args(unit_id: str) -> List[str]:
    # `<ws-id>:<slug>` splits into the two args resolve_args takes
    if ":" in unit_id:
        return unit_id.split(":", 1)
    return [unit_id]


def mark(store: Path, unit_id: str, what: str, reason: str = "") -> str:
    ws_id, slug = C.resolve_args(store, _unit_args(unit_id))
    if not slug:
        raise BadArgs(f"BAD_ARGS {unit_id!r} names no unit")

    ws = S.load_workstream(store / ws_id)
    unit = next((u for u in ws.units if u.slug == slug), None)
    if unit is None:
        raise BadArgs(f"BAD_ARGS no unit {slug!r} in {ws_id}")
    log_path = store / ws_id / "units" / slug / "log.md"

    # Parked notes repeat; auto_next.py reads only those at or
    # after --since. Whitespace collapses so the note is one line.
    if what == "parked":
        reason = " ".join(reason.split())
        if not reason:
            raise BadArgs("BAD_ARGS parked needs a reason")
        payload = f"automode parked: {reason}"
        S._append_log_line(log_path, "note", payload)
        return f"marked {slug} {payload}"

    # A stored critic.md re-read as a round writes no
    # critic=done line; this note keeps the round countable.
    if what == "critic-round":
        S._append_log_line(log_path, "note", CRITIC_ROUND)
        return f"marked {slug} {CRITIC_ROUND}"

    if what not in _DECISIONS:
        raise BadArgs(f"BAD_ARGS unknown marker {what!r}")
    payload = _DECISIONS[what]

    # Decisions are written at most once per unit
    if any(k == "decision" and p.strip() == payload
           for _ts, k, p in unit.log):
        return f"unchanged {slug} {payload}"
    S._append_log_line(log_path, "decision", payload)
    return f"marked {slug} {payload}"


def main(argv: List[str]) -> int:
    if len(argv) < 2:
        print("BAD_ARGS usage: mark.py <unit-id> "
              "on|shipped|critic-round|parked <reason...>",
              file=sys.stderr)
        return 2
    try:
        print(mark(_store(), argv[0], argv[1], " ".join(argv[2:])))
    except (BadArgs, C.Pick) as err:
        print(str(err), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
