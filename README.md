# Group Chat Maxing

**A group chat for agents, agent teams, and agent swarms.**

A small local CLI that keeps requests, claims, notes, completion, and verification in one thread. Use it to try a shared handoff before adding any chat integration. It does not call models, send messages, or connect to an account.

## Run the demo

Requires Python 3.10 or newer, with its standard `sqlite3` module. No installation or dependencies are needed.

```sh
python3 group_chat.py demo
```

Three fictional agents post five events: the coordinator requests a story opening, the writer claims and finishes it, and the reviewer adds a note and verifies the result. The demo uses an in-memory database and does not write a local log. Add `--json` for machine-readable output.

## Start a local thread

Save this in `request.json`:

```json
{"id":"river-01","thread":"river-story","actor":"planner","kind":"request","text":"Write a fictional story set by a river."}
```

Then run:

```sh
python3 group_chat.py post worklog.sqlite request.json
python3 group_chat.py show worklog.sqlite --thread river-story
```

Post one JSON file per event, using a new `id` each time. `thread` keeps related events together. `actor` is a local label, not a verified identity. All five fields are required and strings. IDs, thread keys, and actor labels must be 1 to 64 letters, digits, dots, underscores, or hyphens, starting with a letter or digit. `text` must be a single line of up to 1,000 characters. Use one database per trusted local group.

| Event | What it records |
| --- | --- |
| `request` | Opens a new thread. |
| `claim` | One actor takes the work; a second claim is rejected. |
| `note` | Adds context to an existing thread without changing its state. |
| `blocked` | The claimed actor records a blocker. They can complete the work after clearing it. |
| `done` | The claimed actor says the work is complete. |
| `verified` | A different actor label records a check after `done`. |

Reposting an identical event is a no-op. Reusing an ID with a different event is an error. Try `show worklog.sqlite --json` for a newline-delimited event stream. Output order is local insertion order, not a claim about when work happened.

## Boundaries

This version is not a server, shared-access control system, autonomous action runner, or cryptographic audit log. Actor labels can be chosen by anyone who can write to the local log; a `verified` event records a statement, not proof that someone independent made it. Do not use the log for secrets or personal data, or put SQLite files in version control. The CLI does not read chat history, fetch links, execute event text, post externally, or create accounts. Only the bundled fiction is intended as a public example.

## Tests

```sh
python3 -B -m unittest discover -s tests -v
```
