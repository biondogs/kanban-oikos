# Handoff

For whoever, person or agent, continues Kanban-Oikos. State on 2026-12-31. How to work on the code and release it is in
[AGENTS.md](../AGENTS.md); what the plugin does is in the [README](../README.md); this page holds what neither says.

## State

- 0.6.1 (tag `v0.6.1`, commit `932c7e3`) is released. `main` has only documentation after it.
- The entry for Hermes' plugin catalog is [NousResearch/hermes-agent#177794](https://github.com/NousResearch/hermes-agent/pull/177794), from
  branch `add-kanban-oikos` of the fork `biondogs/hermes-agent`. It pins `932c7e3`. Keep that commit reachable.
- The maintainer asked for changes on 0.6.0: `hermes` commands for other profiles should get an explicit list of settings. 0.6.1 does
  that (`PASSED_ON` in `host.py`). It was answered on 2026-12-28. The pull request still says "changes requested".
- The workflows of the pull request wait for a maintainer to approve them, so its CI has not run. The same catalog checks passed
  locally, in strict mode, against the public repository.

## What is open

1. Wait for the new review of #177794. If it asks for a change: fix it here, release, and re-pin on the same branch.
2. Run `run.sh qc` for 0.6.x. The last run against a live Hindsight server was for 0.5.0; it needs a new key.
3. A test by a person, from installing to finished cards. It was planned before publishing and has not happened.
4. Never tested: Windows, and the hosted versions of the memory systems.

## What was tested for 0.6.1

`HERMES="1.1.1 latest main" run.sh all`, when the latest release was 1.1.2: 206 unit tests, 194 end-to-end checks in each of three
gateway modes, 166 checks of every command, option and tool, 70 checks of the other memory systems in each mode, and 219 checks of
the `qc` run against a fake server. All passed on each version.

## Decisions

- Hermes 1.1.1 or later only, because the SDK begins there. `12a8c94` is the last commit that runs on 1.0.7.
- Only `hermes_sdk` and `hermes` commands that print JSON. What cannot be done that way is left out; Holographic was dropped for that.
- Hindsight comes first. Another memory system is supported when it works through the SDK. The steps its users must do belong in
  `INSTALL.md`, the skill `connect` and what `check` prints.
- For anyone who runs Hermes. No default, document or test may assume particular machines or servers.
- Agents may suggest rules and skills; only the operator puts them into effect.
- The catalog entry named `oikos` is an unrelated Desktop plugin. This one is `kanban-oikos`, and replaces `kanban-memory-banks`.

## Facts that cost time to find

**Hermes**

- A worker's process has `HERMES_KANBAN_TASK`. The commands its agent runs in the terminal do not, but keep `HERMES_KANBAN_DB`,
  `HERMES_KANBAN_BOARD` and `HERMES_KANBAN_WORKSPACE`. `HERMES_KANBAN_DB` makes every board name open one database there, so `sync` once
  sent a worker's cards to the banks of other boards. Hence `pinned_board`, and the names in the last group of `PASSED_ON`.
- Hermes knows its own temporary folder by `HERMES_SCRATCH_DIR`. A child that gets `TMPDIR` without it keeps the parent profile's folder.
- A process holds the `.env` of one profile, and a child's own `.env` replaces only the names it defines. An inherited key therefore
  makes a profile without one look fine.
- A plugin has 10 seconds to load by default. Many containers on one machine exceed that, and the plugin is then missing without an error.
- Hermes rewrites `gateway.multiplex_profiles: false` to `true`; `gateway.standalone` is what gives a profile its own gateway.
- Workers that all start the shared gateway at once can collide. The tests start it first.

**Memory systems**, as tested in December 2026

- Hindsight 2.0.0: `HINDSIGHT_BANK_ID` beats the bank in its file, but not `bank_id_template`, a `chats` entry or a trusted project's file.
- Honcho 1.3.3: no variable names a workspace. `HERMES_HONCHO_HOST` names a block of `honcho.json`, hence one block per board. A block
  without `memoryFilesUploaded` uploads the profile's private `MEMORY.md`. Conclusions cannot be replaced, so a record is added, read
  back, and the older ones deleted. `honcho_search` searches messages and does not find them.
- mem0 1.3.0: `user_id` in `mem0.json` beats `MEM0_USER_ID`, and setup always writes one. The server reads the user `*` as everybody.
- OpenViking 3.0.2: the profile's `.env` beats the process environment. A user's key fixes the account. Its MCP tools, and turns queued
  while the server is down, do not follow the board.
- supermemory 2.0.0: `memory_scope: user`, which setup writes, adds a suffix to the namespace, and the agent then misses the board's
  records. PATCH replaces a document; a second POST with its id appends to it.

## How to test a change

- Passing scripts are the first step. Then use the feature in a real Hermes, in a container, as its user would.
- Changes to installing, settings, keys, permissions or code that several parts share need the whole of `run.sh all` before merging.
- Every bug gets a test that fails without the fix.
- Say what was not tested. "Unit tests only" is not "tested".

## Material that is not published

`private/` is ignored by git, because this repository is public. It exists only on the maintainer's machine, and
`git clean -x` would delete it. `private/README.md` lists what is in it. Validate a fresh clone, not a folder that holds it.
