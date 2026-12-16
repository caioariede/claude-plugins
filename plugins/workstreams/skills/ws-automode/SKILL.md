---
name: ws-automode
description: Use when the user wants a workstream run unattended end to end - any time after ws-init, advance every unit through plan, execute, review and ship, start planned and proposed units, stack as needed, and stop only when nothing can move. Not for a single step (ws-next routes, ws-resume advances one unit).
argument-hint: '[ws-id] [--plan-model <m>] [--exec-model <m>] [--max-new-units N] ["<custom instructions>"]'
metadata:
  version: "0.1.0"
  author: Caio Ariede
compatibility: requires python3 and the active forge CLI (gh by default) on PATH
---

# ws-automode - run a workstream unattended

**Subagent guard:** if invoked from a subagent context, refuse and direct the parent session to run `/ws-automode`.

**Required first:** load the `ws` skill.

**Input:** `$ARGUMENTS` =
- `[ws-id]` - resolved by `auto_next.py` (SPEC §Command scope).
- `--plan-model <m>`, `--exec-model <m>` - free text, passed verbatim as the model of the plan and execute subagents. No validation. Omitted: no override. A dispatch the runtime rejects for its model stops the run and reports the runtime's error.
- `--max-new-units N` - units this run may start. Default 8.
- `"<custom instructions>"` - the remaining free text. Passed verbatim to every phase subagent and applied at ship. May name a skill or command to use in place of a flavor op; it runs inside that phase's subagent. Never overrides store bookkeeping, the safety rules, or the non-interactive contract.

Placeholders: `<this-skill-dir>` = this ws-automode skill's dir; `<resume-dir>` = the `ws-resume` skill's dir; `<ws-config-dir>` = the `ws-config` skill's dir; `<worktree>` = the unit's worktree path, located in prepare; `<store>` per SPEC §Store layout.

## Non-interactive contract

Nothing in this run asks a question, and nothing is answered on a skill's behalf: flavor ops, hooks, and any skill named in custom instructions.

- A step that would ask takes its own documented default and continues.
- A step with no default, or one that cannot finish without an answer, fails; park its unit.
- Never adapt a skill to make it fit. A skill that needs a main session or a confirmation parks its unit.
- Interactive flavor hooks (SPEC §Flavor hooks) never fire.

## Preflight

Before any store write:

1. `date -u +%Y-%m-%dT%H:%M:%SZ` -> `<since>`; `gh repo view --json nameWithOwner -q .nameWithOwner` (in the cwd repo) -> `<repo>`.
2. `python3 <this-skill-dir>/scripts/auto_next.py [ws-id] --since <since> --repo <repo>`. Exit 2: relay stderr and stop (`MANY_WORKSTREAMS`, `AMBIGUOUS`, `NO_MATCH`, `NO_STORE`, `BAD_ARGS`). Take `<ws-id>` from the `Workstream:` line of the output, for later calls.
3. `python3 <ws-config-dir>/scripts/config.py show` (not the interactive `ws-config` skill). Act only on `required:` lines: relay any and stop.

## Loop

Repeat:

```
python3 <this-skill-dir>/scripts/auto_next.py <ws-id> --since <since> --repo <repo> --max-new-units <N>
```

Act on the first line, then print `[automode] <unit>: <phase> -> <result>`:

| Step | Action |
|------|--------|
| `move <unit> restack` | `ws-restack <unit>`. Conflict: `git -C <worktree> rebase --abort`, then park. |
| `move <unit> resume` | Advance the unit (Auto policy). |
| `move <unit> finish` | Advance the unit (Auto policy) from its pending phase, then Ship. |
| `start <slug>` | `ws-start <ws-id> "<what>" --slug <slug>` (`<what>` = the text after `What: `). No `hook-ws-start-after`, no window. If `ws-start` fails or would ask (e.g. existing slug): end the run and report it. |
| `propose` | Propose a unit (below). None startable: end the run. |
| `idle` | End the run. |

**No-progress guard.** Progress state = `phase.py <unit>`'s token, the count of `- [x]` lines in the unit's `progress.md`, the line count of its `log.md`, the worktree state (`git -C <worktree> rev-parse HEAD` plus `git -C <worktree> status --porcelain`), and the plan file's content hash (`git hash-object <plan-path>`, when a `plan` line exists). Record it around every `move` and after every step inside a unit (each Auto policy action). All of it unchanged after: park the unit (`no progress`). A move that ends at the blocked-awareness guard (unmet needs) is exempt: the unit is left, not parked.

**Phase-clearing guard.** Some actions always append a log line (`ws-critic`, `ws-prewalk`), so the guard above sees progress even when their phase never clears. After an action whose job is to clear its phase (`plan`, `prewalk`, `plan-pause`, `critic`), an unchanged `phase.py` token parks the unit (`no progress`), whatever else changed. The first prewalk replan is the exception: it revises the plan and reruns prewalk.

All state lives in the store. After a compaction or interruption, re-derive `<ws-id>` and keep the original `<since>` if known; a new `<since>` only restarts the per-run counters.

## Propose a unit

Material: the `Proposable:`, `Covered:`, `Design:`, `ActiveFocus:`, `FocusQueue:` and `Bases:` blocks. Walk the ws-next lanes in order: follow-ups with `blocks=`, active focus, design spec, unit follow-ups, workstream follow-ups. Start the **first startable** candidate and stop walking.

- Never re-propose `Covered:` scope (dropped and superseded units included).
- A candidate wider than one outcome is narrowed to its first shippable slice.
- **Held back** (skip, name in the report): scope belonging to another repo, or a candidate that depends on unmerged work in two separate chains.
- **Stacking** from `Bases:`: depends on no unmerged work -> no `--base`; depends on one chain -> `--base` is that chain's tip (the listed slug no other line names in `stacked-on=`).
- Run `ws-start <ws-id> "<what>" [--base <slug>] [--claims <every follow-up it closes>]`. No confirmation, no window.
- No startable candidate across all lanes: end the run.

## Auto policy

Per unit, follow `ws-resume` steps 1-4 (resolve, prepare, blocked-awareness guard, `phase.py <unit> --emit-gate` without `--headless`), with one change: unmet needs at the blocked-awareness guard never ask for an override; leave the unit and return to the loop, without parking. Then:

- First time: `python3 <this-skill-dir>/scripts/mark.py <ws-id>:<slug> on`.
- **Prepare additions:** uncommitted changes in the worktree are in-progress work; hand them to the execute subagent, never stash, reset or discard. Verification failing before automode changed anything in the unit (no task checked since `on`, clean worktree): park (`broken baseline`).

Re-run `phase.py <unit> --emit-gate` after each step until `done` or park. Gates are relayed as a line, never as a prompt; `stop: true` does not stop this loop.

| Phase | Action |
|-------|--------|
| `plan` | Plan subagent (`--plan-model`): run the flavor `plan` op through plan save, stop before any execution handoff. Then append `plan <absolute-path>` to `log.md` when absent (SPEC §Plan path). |
| `prewalk-config` | Park (`prewalk config missing`); preflight should have caught it. |
| `prewalk` | Run `ws-prewalk` for the unit; skip its closing model-switch stop. On `replan recommended` (`ws-prewalk` writes the `note prewalk: replan recommended` line itself before this check): first such note since `<since>`: the plan subagent revises the plan with the stated reason and prewalk reruns; second: park (`replan twice`). |
| `plan-pause` | `python3 <resume-dir>/scripts/confirm_plan.py <slug> --kind unit --reason automode --context spec-driven-development=inline`. Any `refused ...` output: park the unit with that text. |
| `loop` | Execute subagent (`--exec-model`): work every unchecked task and follow-up under SPEC §File formats (External executors). |
| `critic` | Run `ws-critic` for the unit, then Critic findings. |
| `blocked` | Leave the unit; return to the loop. Not parked, no override confirmation. |
| `done` | Ship gate, then Ship when `automode=shipped` is absent, or when it is present and the worktree has commits not on its upstream (Reship). Return to the loop. `chain_ws_next` does not run. |

## Subagent brief

The brief is the subagent's only context. Include: the unit id; the worktree path (all work happens there); `charter.md` and `design:` paths; the plan path (SPEC §Plan path for `plan`, the `log.md` `plan` line for execute); the op or named skill to run; the custom instructions verbatim; the Non-interactive contract above; for execute, SPEC §File formats (External executors) (check off via `python3 <resume-dir>/scripts/check_progress.py <unit> T<n>|F<n>`, never hand-edit `progress.md`).

It must end with exactly one status line:

- `status: done` - execute adds `shipped: yes` when it also shipped the unit.
- `status: failed <reason>`
- `status: needs-answer <question>`

`failed` on verification: re-dispatch with the failure output, at most twice, then park (`verification failing`). `needs-answer`, any other `failed`, or no status line: park with that text.

## Critic findings

From `units/<slug>/critic.md`:

- Blocking findings and missing requirements within the charter: `ws-backlog "<finding>" --here --to <ws-id>:<slug>` each. The unit returns to `loop`.
- Blocking findings outside the charter: `ws-backlog "<finding>" --defer --to <ws-id>:<slug>`.
- Minor notes: leave in `critic.md`; list in the report.

Rounds = `critic=done` decision lines plus `note automode critic round` lines, both since `<since>`. After the second, a `verdict=NOT_READY` parks the unit (`critic not ready`). A `verdict=NOT_READY` with no finding inside the charter parks the unit at once (`critic not ready`): nothing would return it to `loop`.

**Ship gate.** Never ship a unit whose latest `critic=done` line says `verdict=NOT_READY`. On a re-run the critic phase may read as done for the unchanged digest. Only when the latest `critic=done` line is older than `<since>`, treat the stored `critic.md` as a new round (file findings while rounds remain, else park; a NOT_READY with no in-charter finding parks at once). Record that round with `python3 <this-skill-dir>/scripts/mark.py <ws-id>:<slug> critic-round` before filing its findings, so it counts toward the two-round limit across a compaction. A NOT_READY line at or after `<since>` is never re-read as a new round.

## Ship

For a code-complete unit with no pending phase, no `automode=shipped` (or a Reship, below), passing the ship gate:

1. Run verification. Failing: re-dispatch execute with the output (same two-attempt limit).
2. If the execute subagent reported `shipped: yes`, skip to 4.
3. Run the active `spec-driven-development` flavor's `ship` op non-interactively, or what the custom instructions say instead. The result (PR or not, draft or ready) is the op's business. A PR's base is the unit's recorded base.
4. `python3 <this-skill-dir>/scripts/mark.py <ws-id>:<slug> shipped` (idempotent: one line per unit).

**Reship.** A unit with `automode=shipped` that reaches `done` with commits not on its upstream (`git -C <worktree> rev-list --count @{u}..HEAD` above 0, e.g. after a follow-up added in PR review) runs the Ship steps again. A branch with no upstream (the ship op kept it local) has nothing to compare against: skip Reship. Accepted gap: if a run dies between the fix commit and that push, the next run reads the unit as shipped and done and does not surface it; `ws-resume` on it, or a manual push, completes it.

## Parking

`python3 <this-skill-dir>/scripts/mark.py <ws-id>:<slug> parked <reason>` (whitespace in the reason collapses to one line). Reasons: restack conflict, `broken baseline`, `verification failing`, `no progress` (including a phase-clearing action that left its phase unchanged), `replan twice`, `prewalk config missing`, `critic not ready`, the text of a `refused ...` output from `confirm_plan.py`, a subagent's `needs-answer` or failure text. `auto_next.py` then skips the unit and everything stacked on or needing it for this run. A later `/ws-automode` retries it.

## Safety rules

Never merge a PR, drop a unit, hard-reset, discard uncommitted work, or force-push beyond SPEC §Restack reconciliation. Never bypass linters, git hooks or commit signing; a failing or hanging one is a failed step. One run per workstream at a time.

## Report

When the run ends, from the last `auto_next.py` output plus the run's own record:

- shipped: slug, base, PR link when one exists;
- parked: slug, reason (`Parked:`);
- blocked: slug, needs, including dropped/removed blockers (`Blocked:`); never `ws-block clear` them;
- waiting: `Waiting:`;
- not started: held-back candidates, `OtherRepo:` units, and `Cap: reached`;
- minor critic notes per unit;
- an empty workstream (ended at once: no planned units, no design, no focus, no follow-ups): say to add a design or run `ws-start`.

## Chain

None. The report is the end of the run; offer `ws-board` once (opt-out).
