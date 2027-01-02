# Release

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
