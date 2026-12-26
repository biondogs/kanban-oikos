# Plan: more memory systems

Status: research only, nothing is built. Read on 2026-12-26 from Hermes main `e690392011af` and from each memory plugin at the
commit its Hermes catalog entry pins. This comes from reading source. Nothing here has been run except the Hindsight path.

## Question

Today the plugin works with Hindsight only. Can a board get its own memory in other systems without custom code for each?

**Mostly yes for reading and writing during a card, no for the exact card record.**

## Two jobs, two answers

| Job | Today | Without code per system? |
|---|---|---|
| A. The agent uses the board's memory while it works a card | sets `HINDSIGHT_BANK_ID` in the worker | mostly: a table of setting names, then one generic wrapper |
| B. One exact record per finished or blocked card | Hindsight's HTTP API | no: a small save function per system |

## What Hermes offers at the base level

- `memory.provider` in a profile's `config.yaml` names one external memory plugin. There is no board-level memory setting.
- Every memory plugin implements `MemoryProvider` (`agent/memory_provider.py`). Hermes calls `initialize()` with
  `hermes_home`, `agent_identity` (the profile) and `agent_workspace`.
- `agent_workspace` is the natural slot for a board, but Hermes always sends `"hermes"`
  (`agent/agent_init_memory_provider.py:167`). Pull request NousResearch/hermes-agent#77554 would send the board. It was open
  and last updated on 2026-08-03.
- Even then, of the eight plugins below only Hindsight reads `agent_workspace` (`{workspace}` in `bank_id_template`).

## How each system separates memory

| System | What separates memory | Set by environment? | Notes |
|---|---|---|---|
| Hindsight | bank | `HINDSIGHT_BANK_ID` | works today |
| Supermemory | namespace | `SUPERMEMORY_NAMESPACE` | wins over its config file |
| RetainDB | project | `RETAINDB_PROJECT` | wins over its config file |
| OpenViking | account, user, agent | `OPENVIKING_USER` and others | check whether its config file wins |
| Mem0 | user id | `MEM0_USER_ID` | `mem0.json` wins, so only if that has no user id |
| Honcho | workspace | no | only `honcho.json` in the profile's home |
| Holographic | database file | no | by default in the profile's home |
| ByteRover | folder | no | `byterover/` in the profile's home |

## Options for job A

1. **A table of setting names (recommended first).** The present mechanism, with the variable looked up by
   `memory.provider`. One line per system. Covers the first five rows, two with a condition.
2. **One generic wrapper.** Our plugin becomes the profile's `memory.provider` and loads the real one inside, giving it a
   home folder per board. This should cover the last three rows, because all of them keep their settings or data in the home.
   Costs: every profile must change `memory.provider`; each call has to run with that home bound; keys must still come from
   the real profile; loading another provider is not a public Hermes API.
3. **A profile per board.** Needs no code: assign cards to a profile made for that board. Profiles then multiply with the
   number of boards, and the same agent no longer works several boards.
4. **Fix it in Hermes.** Support #77554, or ask for a board-level memory setting. The cleanest result, not in our control,
   and each memory plugin must also use the value.

## Options for job B

- **A save function per system:** save with an id that replaces the earlier record, and check that the space exists.
- **The provider's own `sync_turn()`:** generic, but it gives no confirmation, so receipts mean little. It cannot replace the
  blocked record, may reword the text, and may be switched off by the agent's own settings, which breaks the rule that
  every card is saved whichever agent worked on it.

Without a save function, a system would get job A only, and `check` must say so.

## Plan

1. Choose one second system that is really in use. Candidates by effort: Supermemory or RetainDB first (one variable that wins).
2. Trial in a container: two boards, one agent, the variable set as today. Prove separation on the provider's side.
3. Move the Hindsight parts of `records.py` behind a small interface: connect, save, exists. No behaviour change.
4. Add the table and that system's save function. Extend the end-to-end test with it.
5. Consider the wrapper only if Honcho, Holographic or ByteRover is wanted.

## Open questions

- Does the chosen system replace a record that is sent again with the same id?
- Does the plugin read the variable when several profiles share one gateway? Hindsight's does, in the worker process.
- One memory system per board, or per profile? If agents on a board use different ones, the board's memory is split.
- Hermes' new Python SDK has no way to choose a worker's memory space yet. Any design here needs that too.
