# Quickstart — five minutes to a first result

You need Hermes Agent installed and a checkout of this repository. That is the whole
prerequisite list; the detailed matrix is in [SUPPORT-MATRIX.md](SUPPORT-MATRIX.md) and you do not
need it to start.

---

## 0:00 — Install

From the repository root:

```bash
python scripts/install.py            # add --dry-run first if you want to see the plan
```

The installer copies the plugin, the desktop half, and the bundled skills, then turns the plugin on
in `$HERMES_HOME/config.yaml`. Its last screen tells you the two things to do next; they are steps
1 and 2 below.

## 0:30 — Open a new chat

Plugin tools and hooks load at session start, so an already-open chat will not see them. If you
want the cockpit panel above the composer, reload the Hermes Desktop app once.

## 1:00 — Type a goal

```
/swarm add a settings page with tests
```

Two other shapes that work:

```
/swarm turn my meeting notes into a one-page brief
/swarm find why the build is slow and fix it
```

Everything after `/swarm` is your goal, in your words. You do not pick roles, tools, or models —
the coordinator does. Start small the first time: one page, one file, one question.

## 1:30 — What happens next

1. Your chat session becomes the **Vision-Only Primary**: it owns the goal and the final call, and
   it stops editing files itself.
2. A `@coordinator` plans the work, spawns teammates, and checks their output.
3. The chat replies with a short "swarm launch queued" line. That is your cue to wait — or to walk
   away and come back.

A normal small goal is a handful of tasks. Bigger goals (a feature, a report from many sources)
take longer and spawn more teammates.

## 2:30 — Watching it, without watching it

```
/swarm status
```

```text
Swarm · add a settings page with tests
Phase      running · 2 of 5 tasks done · 3 teammates working
Needs you  nothing right now
Next       open the Swarm panel (Desktop) for the live board, or just wait
```

That is the whole status surface: the goal, the phase, how many tasks are done, how many teammates
are working, whether anything needs you, and one next action. `/swarm status --verbose` adds the
full task list, teammate names, and file claims if you want the detail.

## 3:30 — When it needs you

The panel (and the `Needs you` line) says so when a teammate asks for a decision or an action is
waiting for your approval. You get two buttons — **Approve** and **Reject** — in the Overview tab of
the Swarm panel. Nothing else interrupts you: prose questions from teammates do not raise alerts.

While the swarm is running, your own file edits are blocked on purpose. That is the
Vision-Only Primary rule: the team builds, you judge.

## 4:00 — Getting the result

- **Code:** the result is in your repository. Review it, run it, ask for changes in plain chat.
- **A document, brief, or report:** open the **Files** tab in the Swarm panel and read or copy the
  artifact. Downloading straight to disk is not implemented in this tree — copy the text.
- **Anything unclear:** ask in the same chat. It goes to the coordinator, which owns the team.

## 4:30 — Pausing and stopping

| You type | What happens |
|---|---|
| `/swarm pause` | The work pauses and your own tools work again. The swarm stays open. |
| `/swarm resume` | Carries on from the pause. |
| `/swarm stop` | Ends the swarm in this chat. Your tools are yours again. |
| `/swarm status` | Where it is, and whether it needs you. |
| `/swarm help` | The same five verbs, on one screen. |

Those five are the whole command surface. Older spellings (`/swarm off`, `/swarm disarm`,
`/swarm suspend`, `/swarm-status`) are aliases of those verbs and still work. Separately,
`/swarm-goal <goal>`, `/swarm-pause`, and `/swarm-resume` are **campaign commands**: they open,
pause, and resume a multi-round campaign, not the five verbs above. You do not need them for a
normal swarm.

## 5:00 — If something goes wrong

- **`/swarm` says the launch was refused.** The plugin cannot start a turn on this host. Set
  `plugins.entries.hermes-swarm.allow_gateway_injection: true` in `$HERMES_HOME/config.yaml` and
  restart the gateway, or just send the goal as a normal chat message.
- **The agent will not edit files.** A swarm is open in that chat. `/swarm pause` gives you your
  tools back; `/swarm stop` ends it.
- **Nothing changed after installing.** You are in an old session. Open a new chat.
- **`--verify` reports SHA-256 drift right after install.** The installed tree and the checkout
  differ. Re-run `python scripts/install.py`, then `python scripts/install.py --verify`.
- **No panel above the composer.** The cockpit is a Hermes Desktop plugin: reload the app. The
  plugin's tools and commands work without it.

State lives in `$HERMES_HOME/plugin-data/swarm-bus/`. Uninstalling does not delete it — see
[PRIVACY.md](../PRIVACY.md) for what is stored and how to remove it.

## Where to go next

- [ARCHITECTURE.md](ARCHITECTURE.md) — how the pieces fit together.
- [SUPPORT-MATRIX.md](SUPPORT-MATRIX.md) — tested platforms, honestly labelled.
- [BOARD-API.md](BOARD-API.md) — the data the cockpit and gateway expose.
