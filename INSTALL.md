# Install kanban-oikos

## Requirements

- Hermes 1.0.7 or later (tested on 1.0.7 and 1.1.1), and `git`.
- A supported memory plugin, set up in each profile that works cards (`hermes memory setup`): Hindsight 2.0.0 in mode `cloud`
  or `local_external`, or one of the other [memory systems](README.md#memory-systems).

## 1. Install it in every profile that works or closes cards

Each profile has its own plugins, so repeat this per profile (`default`, then each named one):

```bash
hermes -p <profile> plugins install biondogs/kanban-oikos --enable
```

Add `--ref <full 40-character commit>` to pin a version.

From a local checkout, use a `file://` address with an absolute path. Hermes installs the committed state:

```bash
hermes -p <profile> plugins install file:///absolute/path/to/kanban-oikos --enable
```

`./kanban-oikos` does not work: Hermes reads it as a GitHub address.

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

## 3. Check it

```bash
hermes kanban-oikos check
```

It exits 1 and prints `MISSING` lines when a profile lacks this plugin, cannot save its cards, or uses Hindsight without
having it installed, or when a bank does not exist. `note` lines are not faults.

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

## 4. Give boards rules and skills (optional)

```bash
hermes kanban-oikos rules ops --from ops-rules.md
hermes kanban-oikos add-skill ops ./skills/deploy
hermes kanban-oikos suggestions    # what agents suggest, for you to approve or reject
```

## 5. Save older cards (optional)

```bash
hermes kanban-oikos sync --dry-run --all   # list them
hermes kanban-oikos sync --all             # save them; each card costs model time
```

## Uninstall

```bash
hermes -p <profile> plugins remove kanban-oikos
```

The mapping and receipts stay in `~/.hermes/plugin-data/kanban-oikos` until you delete them.
