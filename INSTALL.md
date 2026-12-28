# Install kanban-oikos

## Requirements

- Hermes 1.1.1 or later, and `git`. The `hermes` command must be on the PATH, as Hermes' installer leaves it.
- A supported memory plugin, set up in each profile that works cards (`hermes memory setup`): Hindsight 2.0.0 in mode `cloud`
  or `local_external`, or one of the other [memory systems](README.md#memory-systems).

## 1. Install it in every profile that works or closes cards

Each profile has its own plugins, so repeat this per profile (`default`, then each named one):

```bash
hermes -p <profile> plugins install biondogs/kanban-oikos --enable
```

To install from a checkout, use a `file://` address with its absolute path; Hermes installs the committed state. `./kanban-oikos`
does not work: Hermes reads it as a GitHub address.

Add `--force` to replace an installed version. Restart a gateway that was already running, so that it loads the plugin.

## 2. Map the boards

Once per machine; every profile reads the same mapping:

```bash
hermes kanban-oikos set-board ops ops-memory                  # a Hindsight bank
hermes kanban-oikos set-board lab lab-memory --system mem0    # or another memory system
hermes kanban-oikos set-default default-memory   # optional: every other board
hermes kanban-oikos show
```

A mapping change needs no restart.

While a card is worked, the board's bank replaces the profile's own bank. If the agent should still read its own bank,
add that bank to `recall_additional_banks` in the profile's `hindsight/config.json`.

## 3. Connect the memory system

**Hindsight needs nothing here** if `hermes memory setup` connected it; go on to step 4. The other systems need one step, in every profile that works the board's cards.
Settings are in the profile's folder: `~/.hermes` for the default profile, `~/.hermes/profiles/<name>` for others.

An agent can do this with you: ask it to read the skill `kanban-oikos:connect`.

### Keys

To save cards the plugin needs the key of the board's memory system in the profile's `.env`. It does not use a key in the
system's own files. `hermes memory setup` puts these there: `HINDSIGHT_API_KEY`, `MEM0_API_KEY`, `SUPERMEMORY_API_KEY`. If yours is only
in `hindsight/config.json` or `mem0.json`, add the line yourself. A server that asks for no key needs none.

### supermemory

Set `memory_scope` to `shared` in `supermemory/config.json`. Setup chooses `user`, which splits every bank by user.

### mem0

Only a self-hosted server works. Setup writes a `user_id` to `mem0.json`, and it beats the board's bank. Remove it there, and keep
the profile's own memory with a line in the profile's `.env`:

```
MEM0_USER_ID=<the old user_id>
```

### OpenViking

The profile needs the root key of a server in `trusted` mode, or a server in `dev` mode. Put the key in the profile's `.env` as
`OPENVIKING_API_KEY`. If setup linked the profile to an `ovcli.conf`, which this plugin does not read, also run:

```bash
hermes -p <profile> config set memory.openviking.use_ovcli_config false
hermes -p <profile> config set memory.openviking.endpoint <the server's address>
hermes -p <profile> config set memory.openviking.account <the profile's own account>
```

If its `.env` has `OPENVIKING_ACCOUNT`, remove
that line and keep the value with:

```bash
hermes -p <profile> config set memory.openviking.account <the old value>
```

### Honcho

Put the API key in the profile's `.env` as `HONCHO_API_KEY`. Then add a block for each board to `honcho.json`. Copy the profile's own block (`hermes`, or `hermes_<profile>`), name it like the board's
bank, change `workspace` and `memoryFilesUploaded`, and leave out `apiKey`:

```json
{
  "hosts": {
    "hermes": { "schemaVersion": 2, "workspace": "mine", "peerName": "ana" },
    "ops-memory": { "schemaVersion": 2, "workspace": "ops-memory", "peerName": "ana", "memoryFilesUploaded": "no" }
  }
}
```

- `memoryFilesUploaded` keeps the profile's private `MEMORY.md` out of the board's workspace.
- All blocks share the one key, so it must not be limited to one workspace. A block that holds a sign-in (OAuth) cannot be copied.
- Bank names have only letters, digits, `-` and `_`, and do not begin with `hermes`.

### Holographic and other systems

They cannot be pointed at a board's bank. Use a Hermes profile per board, so that each agent's memory belongs to one board. Its
cards can still be saved to a bank in one of the systems above, if the profile has the settings for it.

## 4. Check it

```bash
hermes kanban-oikos check
```

It exits 1 and prints `MISSING` lines when a profile lacks this plugin, cannot save its cards, or still needs a step from above, or
when a bank does not exist. `note` lines are not faults.

After a card has run, the profile's log shows both sides:

```
kanban-oikos: board 'ops' uses bank 'ops-memory'
Hindsight initialized: ... bank=ops-memory ...
```

No `Hindsight initialized` line means that Hindsight did not start. The usual cause is that the Python package
`hindsight_client` cannot be imported, and Hindsight says very little about it.

No `kanban-oikos` line, although the bank is right, means that Hermes gave up on the plugin while it was loading: by default
a plugin has 10 seconds, which an overloaded machine can exceed. The card is then not saved until the next save on that board
or `sync`. Raise the limit with `hermes -p <profile> config set plugins.load_timeout_seconds 60`.

## 5. Give boards rules and skills (optional)

```bash
hermes kanban-oikos rules ops --from ops-rules.md
hermes kanban-oikos add-skill ops ./skills/deploy
hermes kanban-oikos suggestions    # what agents suggest, for you to approve or reject
```

## 6. Save older cards (optional)

```bash
hermes kanban-oikos sync --dry-run --all   # list them
hermes kanban-oikos sync --all             # save them; each card costs model time
```

## Uninstall

```bash
hermes -p <profile> plugins remove kanban-oikos
```

The mapping, receipts, rules, skills and suggestions stay in `~/.hermes/plugin-data/kanban-oikos` until you delete them.
