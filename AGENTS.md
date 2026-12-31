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

## Release

1. Work on a branch. Raise `version` in `plugin.yaml` and add the changes to `CHANGELOG.md`.
2. `HERMES="1.1.1 latest main" bash test/e2e/run.sh all` passes, and so does `run.sh qc` against a Hindsight server.
   `qc` deletes its own banks; look that none named `oikos-qc-*` is left.
3. Copy `test/e2e/results` to a place outside the repository.
4. Merge into `main`, tag `v<version>`, push both, and look that a fresh clone passes the strict check.
5. Clean up, only after the merge is pushed:
   - `bash test/e2e/run.sh clean`, once more for every `IMAGE` that was used;
   - delete the merged branch, copies of server keys, and scratch folders. First save what exists only there;
   - Docker's build cache is shared with other projects, so clear it only if its owner agrees.
6. Re-pin the entry in Hermes' plugin catalog, `plugin-catalog/kanban-oikos.yaml` in NousResearch/hermes-agent, by a pull request
   (0.6.1 is in #177794):
   - set `sha` to the full commit and `version` to match, and update the entry when tools, hooks or disclosures changed;
   - in a checkout of their `main` with only this entry committed on top, `scripts/validate_plugin_catalog.py plugin-catalog/` and
     `scripts/ci/catalog_validate_pinned_entries.py --require-sdk-for-added` pass. The second reads `CHANGED_FILES`;
   - never rewrite history that holds a pinned commit: the catalog drops an entry whose commit is gone.
