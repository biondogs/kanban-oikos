# Working on Kanban-Oikos

The state of the project, open work and past findings are in [docs/HANDOFF.md](docs/HANDOFF.md). Keep it current.

- The plugin may import only `hermes_sdk`. Everything else it needs from Hermes goes through `hermes` commands that print JSON, in
  `host.py`. `hermes plugins validate --require-sdk <folder>` must pass; the folder must be named `kanban-oikos`.
- Keys come only from `host.secret`, by names that `plugin.yaml` lists. Never read `.env`, a login file, or a key in another
  plugin's settings: rule 11 of Hermes' plugin catalog. A process holds the settings of one profile, so `host.hermes` passes on only
  the names in `PASSED_ON`. Add a name there only if it can never be a profile's setting.
- It is for anyone on Hermes 1.1.1 or later. Do not assume a particular machine, server or profile.
- All tests run in containers through `test/e2e/run.sh` (`run.sh help`). Do not install the plugin in your own Hermes to test it.
  `dev` runs the unit tests on the working tree. The images are rebuilt from the working tree on every run.
  They take about 8 GB for each version of Hermes. On a full disk a run fails without a single `FAIL` line.
- A worker's agent runs commands in a different environment than the worker itself. Test that with a real worker
  (`work_a_card` in `test/e2e/guidance_scenario.py`), not by setting variables in a unit test.
- To release, follow [docs/RELEASE.md](docs/RELEASE.md) step by step. Never rewrite history that holds a commit pinned in Hermes' catalog.
