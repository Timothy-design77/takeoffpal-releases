# Front-end cut check

Every release gets a Gemini 4 Neon xhigh review, including releases with no UI changes.
Compare the draft’s Estimator commit with the previous Latest. Look at the UI that changed
and anything the changes make obsolete, including leftover options, dead menu items and
features replaced by newer ones.

**The check only proposes cuts.** It never edits the app, removes a feature, opens a PR
or pushes. Follow up on clearly obsolete items in separate, normal PRs through the risk tiers.
List anything unclear for Tim. Unclear items never block Ship.
**Any removal of a protected feature needs Tim’s explicit yes**, even if Neon calls it
clearly obsolete. A report or passing gate never constitutes approval.

## Before Ship

1. On apartmentserver, use a trusted checkout of the release repo as tim. Operator automation
   can run this step there over SSH. Use an Estimator checkout containing both full commits.
   Read `CANDIDATE` from the draft installer’s `build-manifest.json` field `source_commit`.
   Read `PREVIOUS` from the `Estimator <40 hex characters>` annotation on the previous Latest
   release tag in the release repo. Use the public draft tag, for example `TAG=v5.2.2`.
   Stop if either commit is unknown. Rerun if Latest or the candidate changes.
2. From the release repo root, with `ESTIMATOR` set to the Estimator checkout, run

   ```sh
   python3 -IB .github/cut_check.py "$TAG" "$ESTIMATOR" "$CANDIDATE" "$PREVIOUS" &&
   python3 -I .github/check_cut_check.py "$TAG" "$CANDIDATE" cut-check
   ```

3. Check both files for accuracy and sensitive information before publication. Review any
   possible protected-feature matches, including paraphrases. The release operator submits
   **only** `cut-check/<tag>/cut-check.json` and `cut-check/<tag>/cut-check.md` in a record PR
   to the release repo. Merge that PR before manual Ship or before the draft is eligible for
   auto-publish. A later report alone might not cause an automatic retry.
4. Ship's fresh-install E2E record step (.github/check-e2e-record.py, run on every platform leg) first runs
   .github/check_cut_check.py for desktop releases, so ship.yml itself is unchanged. It checks the committed files for this tag and exact Estimator commit on every platform.
   When Ship has the previous Latest annotation, it also compares the recorded baseline.
   Missing or invalid evidence blocks publication. JSON records the proposals and the
   `unclear_for_tim` list. The Markdown is for review. A failed model or parse writes no
   new record. Never reuse an earlier report after a failed run.

## How the review runs

The generator reads Git objects without checking them out. It uses the E2E customer paths,
plus site media and bundled legal text. The private input has a candidate UI inventory,
changed paths, protected names and a diff including deletions. An empty UI diff still goes
to Neon. No app checkout or release credentials are passed to the model.

By default tim runs the checked-in `.github/tier_runner/cut-check-run` script via
`sudo -n -H -u tpreview -- /bin/bash -c`. Only use trusted release code. A separate root-owned
executable at `/usr/local/libexec/cut-check-run` can be selected with `--installed-runner`.
It accepts no arguments and reads the private input on stdin. Both paths use a private
temporary directory, a clean environment and the tier runner’s Neon plan flags.
The Estimator-only runner and its fixed review command cannot generate this report from
release-repo Actions. PR CI runs local tests with a stub. `CUT_CHECK_MODEL_CMD` is for tests
only. It marks the result `model_mode=test`, which Ship rejects.

## Protected features

Pop-out side panels for dual monitors and the selected model name in chat are always
protected. The generator also reads the candidate’s `protected-features.json`,
`.github/protected-features.json` and `frontend/protected-features.json` when present.
Each can be a JSON array or an object with a `features` or `protected_features` array.
Entries are names or objects like `{"name":"Pinned plans","id":"pinned-plans","aliases":["Saved pins"]}`.
Malformed lists stop generation. If no file exists, `protected_list_found` is false and the
two permanent protections remain in force.

The generator sets `action=proposal_only` itself. It matches names, IDs and aliases across
the item, location and reason, ignoring case, spacing and punctuation. Matches carry
`protected=true` and `needs_tim_yes=true`. Text matching can miss paraphrases. The
protected-features CI check on any actual removal is a separate safeguard.
