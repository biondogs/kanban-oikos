# Changelog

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
