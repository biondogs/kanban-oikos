<img src="assets/icon.svg" width="64" height="64" alt="">

# Kanban-Oikos

Hermes Agent plugin `kanban-oikos`: **every card on a board is saved to that board's
memory, whichever agent worked on it.** The memory is a [Hindsight](https://hindsight.vectorize.io) bank, or a space in
another of [these systems](#memory-systems).

1. **Bank choice.** While an agent works a card, its memory session reads from and writes to the board's bank.
2. **Card record.** When a card is finished or blocked, the plugin saves one short record of it to the board's bank.
   This does not depend on the agent's own memory settings.
3. **Rules and skills.** A board can have its own rules and skills. Every agent that works one of its cards gets them.

Chats and scheduled jobs are not affected, and no transcripts are saved.

Built on Hermes' Python plugin SDK. Needs Hermes 1.1.1 or later. Tested on Linux (everything, in containers) and macOS (unit
tests only); not yet on Windows. Installation: [`INSTALL.md`](INSTALL.md).

## Know this first

- **Install and enable the plugin in every profile that works or closes cards.** Each Hermes profile has its own
  plugins. A card closed by a profile without the plugin is saved later, by `sync` or by the next save on that board.
- **A mapped board's bank replaces the profile's own bank while a card is worked.** An agent that should still read its
  own bank needs that bank in `recall_additional_banks` in its `hindsight/config.json`.
- **Some Hindsight settings take precedence over the board's bank** in the agent's session: a `chats` entry with its own
  `bank_id`, a `bank_id_template`, and a `.hindsight/config.toml` in a repository listed in `trusted_project_dirs`.
  `check` lists them. The card record still goes to the board's bank.
- `plugins.isolation: host` runs plugins in another process, so the plugin cannot choose the bank there. The Hermes
  default, `in_process`, works.

## Memory systems

"Bank" stands for what each system calls a separate memory. `set-board <board> <bank> --system <system>` chooses where a
board's records go; without `--system` it is Hindsight. While an agent works a card, its own memory system is used, pointed at
a bank of the same name. Agents of one board share a memory only if they use the board's system.

| `--system` | A bank is a | You connect it by | Limits |
|---|---|---|---|
| `hindsight` | bank | nothing | mode `cloud` or `local_external`; see above |
| `supermemory` | namespace | setting `memory_scope` to `shared` | records are found by searching, automatic recall does not bring them up |
| `mem0` | user id | moving `user_id` from `mem0.json` to `.env` | a self-hosted server; no records with Mem0 Cloud or mode `oss` |
| `openviking` | account | keeping `OPENVIKING_ACCOUNT` out of `.env`, and the key in it | a root key on a `trusted` server, or a `dev` server; not a user's API key, a linked `ovcli.conf` or `quick_local`; turns queued while the server is down go to the next session's account |
| `honcho` | workspace | adding a block per board to `honcho.json`, and `HONCHO_API_KEY` | one API key for all boards, not limited to one workspace; `honcho_search` does not find card records, they reach the agent through what Honcho concludes from them |

[`INSTALL.md`](INSTALL.md#3-connect-the-memory-system) has the steps. `check` names a step that is missing. Until it is done, the
agent does not share the board's memory: it keeps its own or, with supermemory, gets a part of the board's for each user. Its
log says why. The cards are saved all the same, if the profile has the system's [key](INSTALL.md#keys).

**Any other system**, such as Holographic, cannot be pointed at a board's bank by a plugin. Its agents can work the cards, and
their cards are saved if the profile also has the settings of the board's system. To give such agents a memory per board, use a
Hermes profile per board.

## What it touches

- **Network:** card records go to the server that the active profile already uses for the board's memory system, and nowhere
  else. For Hindsight that is the address in `hindsight/config.json` or `HINDSIGHT_API_URL`, else
  `api.hindsight.vectorize.io` in cloud mode or `localhost:8888`. A record holds the board, card id, outcome, title, agent,
  summary or reason, and card text. No telemetry.
- **Credentials:** it asks Hermes for the key of the board's memory system (`HINDSIGHT_API_KEY`, `HONCHO_API_KEY`, `MEM0_API_KEY`,
  `OPENVIKING_API_KEY` or `SUPERMEMORY_API_KEY`) and takes it from nowhere else: not from `.env`, a login file or a key in a
  memory system's settings. The key goes only to that server; it is never stored, logged or shown, and redirects are refused.
- **Runs Hermes' own command line:** the SDK has no access to kanban boards or `config.yaml`, so the plugin runs `hermes kanban`
  (`boards list`, `list`, `show`), `hermes config get`, `hermes plugins list` and its own `profile` command, each with `--json` or
  JSON output, and only to read. These commands get a short, fixed list of environment variables (`PASSED_ON` in
  `host.py`), with no key or setting of the profile that runs them, and load their own profile's. It runs no other program and no shell.
- **Reads outside its own data:** the active profile's `hindsight/config.json`, `honcho.json`, `mem0.json`, `supermemory.json` and
  `supermemory/config.json`, for the server's address, the bank and similar settings. If one of them also holds a key, the plugin
  does not use it.
- **Writes:** its mapping, receipts, rules, skills and suggestions in `<kanban home>/plugin-data/kanban-oikos/`. In a worker process
  it sets the variables that choose the bank: `HINDSIGHT_BANK_ID`, `MEM0_USER_ID`, `OPENVIKING_ACCOUNT`, `SUPERMEMORY_NAMESPACE` and,
  when `honcho.json` has the board's block, `HERMES_HONCHO_HOST`.
- **Instructions:** a board's rules and always-on skills go into the requests of the workers of that board.
- **Nothing else:** no background processes, dependencies or self-updates. It uses only the public SDK; no internal Hermes module.

## Commands

```bash
hermes kanban-oikos set-board <board> <bank> [--system S]   # map a board
hermes kanban-oikos unset-board <board>
hermes kanban-oikos set-default <bank>         # bank of every unmapped board
hermes kanban-oikos show
hermes kanban-oikos check                      # exit 1 if anything is missing
hermes kanban-oikos sync [--board B] [--dry-run] [--all]
hermes -p <profile> kanban-oikos profile [--bank B] [--system S]   # what a profile lacks for a bank, as JSON
```

The commands for rules and skills are [below](#rules-and-skills).

- `check` lists, for each mapped board, the profiles assigned to its cards in the last 30 days, and says whether each
  can save its cards and use the board's bank. It also checks that the bank exists on the server. `MISSING` lines are
  faults and give exit code 1. `note` lines do not: an assignee that is no profile on this machine (a person, an outside
  agent, or a misspelled name), or a profile with another memory system than the board's. Such an agent cannot read the
  board's records, but its cards are still saved if the profile has the settings of the board's system.
- `sync` saves finished and blocked cards that have no receipt. It ignores cards closed before the board was mapped,
  unless you pass `--all`: a board can hold many old cards, and saving each one costs model time. `--all` also sends cards
  again whose receipt names another bank, for example after a board got a new one. It uses the settings of the active profile;
  for a board in a system that only another profile uses, run it with `hermes -p <profile>`.

- `check` and `sync` are for you: they do not run in the terminal of an agent that works a card.
- `profile` is how `check` asks each profile. It is of use in scripts.

The read-only `kanban_memory_bank` tool shows agents the mapping, the session's bank and the last 5 saved cards. The skill
`kanban-oikos:connect` ([read it](skills/connect/SKILL.md)) tells an agent how to set all this up for you.

## Rules and skills

They work with any memory system, and on boards without a bank.

```bash
hermes kanban-oikos rules <board> [--from FILE | --clear]           # without an option: print them
hermes kanban-oikos skills <board>
hermes kanban-oikos add-skill <board> <folder> [--always]           # a folder with a SKILL.md
hermes kanban-oikos set-skill <board> <skill> offered|always
hermes kanban-oikos remove-skill <board> <skill>
hermes kanban-oikos suggestions                                     # what agents suggest
hermes kanban-oikos approve <id> [--replace] | reject <id>
```

- **Rules** are part of the instructions of every worker of the board, up to 3,700 characters.
- **Skills** are listed in the instructions of the board's workers, and an agent reads one with the tool
  `kanban_board_skill` when it is useful. A skill that is always on is given to every worker in full. All always-on skills of
  a board together may have 9,000 characters.
- **Suggestions:** a worker can suggest a rule or a skill with the tool `kanban_suggest_guidance`. It changes nothing until
  you approve it. At most 20 can wait per board.
- A change applies to the next card. `check` reports rules and skills that workers cannot get as written.
- The files are in `<kanban home>/plugin-data/kanban-oikos/boards/<board>/`, and you may edit them there. The commands that
  change them refuse to run inside a worker. That is no security barrier: an agent that may edit files outside its
  workspace could also edit these.

## Mapping

One file for every profile on the machine, `<kanban home>/plugin-data/kanban-oikos/config.json` (the kanban home is
normally `~/.hermes`):

```json
{
  "boards": { "ops": { "bank": "ops-memory", "system": "mem0", "mapped_at": 1766620800 } },
  "default": { "bank": "default-memory", "mapped_at": 1766620800 }
}
```

`system` is optional. `mapped_at` is when the board got this bank. The commands maintain it. The mapping is read when a worker
starts and whenever a card is closed, so a change needs no gateway restart. One invalid entry disables the whole mapping, with
one warning.

`additional_banks` is ignored: recall banks belong in Hindsight's own settings.

## The card record

Plain text: board, card id, outcome, title, agent, then the summary or reason (up to 6,000 characters) and the card text
(up to 2,000). Hermes' own redaction removes secrets first. The tags are `agent:<assignee>`, `board:<board>` and `kanban`.

The document id is `kanban:<board>:<card>`. A later record of a card takes the place of the earlier one, so a card that is
blocked and later completed ends with one current record.

For Hindsight, the server address comes from the active profile's `hindsight/config.json`, then from `HINDSIGHT_API_URL`, and the
key from `HINDSIGHT_API_KEY`. The modes `cloud` and `local_external` are supported; with `local_embedded` no card records are
saved. A request may take 5 seconds. A failure logs one warning and never affects the card.

Each saved card leaves a receipt in `<kanban home>/plugin-data/kanban-oikos/receipts/`. After a successful save the
plugin also saves up to 3 missed cards of the same board. Cards blocked a second time or by a dependency wait for `sync`.

A card that Hermes itself parks after repeated worker failures is not recorded: Hermes reports no block for it.

## Tests

Everything runs in containers, so it needs only Docker, and a network to build the images:

```bash
bash test/e2e/run.sh all    # everything below except qc
bash test/e2e/run.sh dev    # unit tests on the working tree
bash test/e2e/run.sh features   # every command, option and tool, in a real Hermes
bash test/e2e/run.sh test   # end-to-end test, offline, against stub servers
bash test/e2e/run.sh systems   # the same for the other memory systems, with their real Hermes plugins
HINDSIGHT_URL=http://host:8888 HINDSIGHT_KEY_FILE=~/hindsight.key \
  bash test/e2e/run.sh qc   # the same test against a real Hindsight server
bash test/e2e/run.sh clean   # remove the images and results
```

- It tests Hermes 1.1.1 and the latest release. `HERMES=main` tests the code of the next one. `MODES` and `JOBS` narrow a
  run; `run.sh help` lists everything.
- The end-to-end test dispatches real workers with a stub model. It runs four agents (normal settings, `auto_retain: false`,
  a read-only reviewer, and one with another memory provider) on two mapped boards and one unmapped board, with
  `gateway.multiplex_profiles` true and false. Hermes 1.1.1 rewrites `false` to `true`, so a third mode gives each profile
  its own gateway with `gateway.standalone`.
- It checks the bank of every worker's Hindsight session, that every mapped card gives exactly one record in the right
  bank, and that `sync` saves a card that was completed while Hindsight was down.
- `features` also covers what each command refuses, what a worker's agent may run in its terminal, and how `check`, `sync` and
  a broken mapping behave. It fails when a command, option or tool of the plugin was not used.
- `systems` gives Honcho, mem0, OpenViking and supermemory an agent and two boards each. It checks that `check` asks for the
  steps of INSTALL.md, that agents then read and write only their board's bank, that a completed card replaces its blocked record, and that `sync` catches up.
- `qc` also reads the records back from the server. It uses only banks named `oikos-qc-<time>-...`: a relay in the container
  refuses every other bank, and the run deletes its banks at the end. The server's model processes about 15 short texts.

The unit tests run against real Hermes modules and throwaway board databases. In a Python environment with Hermes
installed, `python -m unittest discover -s tests` works too.

## Licence

[MIT](LICENSE)

Created in [OmO](https://omo.dev).
