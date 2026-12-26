# Changelog

## 0.5.0 - 2026-12-26

The plugin uses only Hermes' public SDK and command line, and passes `hermes plugins validate --require-sdk`.

### Changed

- **mem0 and Honcho need a step by you** before agents use a board's bank: see [INSTALL.md](INSTALL.md#3-connect-the-memory-system).
  `check` names what is missing. Until then agents keep their own memory; cards are saved as before.
- After a save, the plugin looks for missed cards that were finished or blocked. Cards blocked a second time or by a dependency
  wait for `sync`.
- `check` counts a supermemory `memory_scope` of `user` or `chat` as `MISSING`; it was a note.
- `sync` and `check` no longer run in the terminal of an agent that works a card: Hermes does not let it list a board's cards.

### Added

- The skill `kanban-oikos:connect`, with which an agent can set up a memory system for you.
- The command `profile`, which prints what a profile lacks for a bank.

### Removed

- **Holographic** as a board's memory: it can only be reached through internal code. Use a Hermes profile per board instead. Its
  files in `plugin-data/kanban-oikos/holographic` stay. Map such boards to another system.

## 0.4.0 - 2026-12-26

Needs Hermes 1.1.1 or later. The plugin is now built on Hermes' Python plugin SDK.

### Added

- **More memory systems:** a board can keep its cards in Holographic, Honcho, mem0, OpenViking or supermemory instead of
  Hindsight, with `set-board <board> <bank> --system <system>`. Agents that use one of them work a card in the board's bank.
- **Rules and skills per board:** every agent that works a card of the board gets them. Agents can suggest a rule or a skill;
  it counts only after the operator approves it.
- `check` covers rules and skills, and says what each profile gets from the board's memory.

### Fixed

- `sync` and `check`, run by a worker's agent in its terminal, read the worker's cards under the name of every board, and
  `sync` saved them to the banks of other boards.

### Changed

- Hermes 1.0.x is no longer supported.
- `sync` gives up only on the memory system that is down, and goes on with boards in others.

## 0.3.0 - 2026-12-26

First version under the name Kanban-Oikos. It replaces `kanban-memory-banks`, which has its own settings: turn that plugin off in
every profile and map the boards again, or cards are saved twice.
