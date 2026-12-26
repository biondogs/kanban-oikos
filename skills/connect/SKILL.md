---
name: connect
description: Set up Kanban-Oikos and connect a memory system (Hindsight, Honcho, mem0, OpenViking, supermemory) to kanban boards, or find out why a board's memory is not used.
---

# Connect a memory system to kanban boards

Kanban-Oikos gives each kanban board its own memory, called its bank. Two things happen per board:

- every finished or blocked card is saved to the board's bank;
- an agent that works a card reads and writes the board's bank instead of its own memory.

## If you are working a card

Nothing to set up. Your memory tools already use the board's bank. Do not change the mapping, rules or skills: the operator
does that. Use `kanban_suggest_guidance` when you learned something that every later agent on the board should know.

## If someone asks you to set it up

1. Run `hermes kanban-oikos check`. Each `MISSING` line names one thing to fix; `note` lines are not faults.
2. Map the board: `hermes kanban-oikos set-board <board> <bank> --system <system>`. Leave out `--system` for Hindsight.
3. Do the step for the memory system below, in **every** profile that works the board's cards.
4. Run `check` again until it exits 0. Then work a card, and look in the profile's `logs/agent.log` for
   `kanban-oikos: board '<board>' uses bank '<bank>'`.

Ask before you edit a settings file, keep a copy of it, and never print a key. Settings are in the profile's folder:
`~/.hermes` for the default profile, `~/.hermes/profiles/<name>` for others.

| System | Step for each profile |
|---|---|
| Hindsight | none; mode `cloud` or `local_external` |
| supermemory | set `memory_scope` to `shared` |
| mem0 | self-hosted only; move `user_id` out of `mem0.json` |
| OpenViking | keep `OPENVIKING_ACCOUNT` out of `.env`; needs a root key, or a server in `dev` mode |
| Honcho | add a block for each board to `honcho.json` |

**mem0.** Setup writes a `user_id` to `mem0.json`, and it beats the board's bank. Remove that line, and keep the profile's own
memory by putting `MEM0_USER_ID=<the old user_id>` in the profile's `.env`.

**OpenViking.** If `.env` has `OPENVIKING_ACCOUNT`, remove it and run
`hermes -p <profile> config set memory.openviking.account <the old value>`.

**Honcho.** In `honcho.json`, copy the profile's own block (`hosts.hermes`, or `hosts.hermes_<profile>`) to a new one that is
named like the board's bank, and change two settings:

```json
{
  "hosts": {
    "hermes": { "schemaVersion": 2, "workspace": "mine", "apiKey": "...", "peerName": "ana" },
    "ops-memory": { "schemaVersion": 2, "workspace": "ops-memory", "apiKey": "...", "peerName": "ana", "memoryFilesUploaded": "no" }
  }
}
```

`memoryFilesUploaded` keeps the profile's private `MEMORY.md` out of the board's workspace. The key must be an API key that is
not limited to one workspace. Do not copy a block that holds a sign-in (OAuth): two blocks cannot share one.

## Any other memory system

Holographic and other systems cannot be pointed at a board's bank. Give each board a Hermes profile of its own instead: then its
agent's memory belongs to that board. Cards can still be saved to a bank in one of the systems above, if the profile has the
settings for it.

## When something is wrong

- **The log says the session does not use the board's memory:** the line names the setting to change.
- **No `kanban-oikos` line at all:** Hermes gave up on the plugin while it loaded. Run
  `hermes -p <profile> config set plugins.load_timeout_seconds 60`.
- **Cards are missing in the bank:** run `hermes kanban-oikos sync --dry-run`, then `sync`.
