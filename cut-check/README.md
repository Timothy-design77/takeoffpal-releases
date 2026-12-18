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

## Automatic, no manual step

1. cut-check-requests.yml runs every 15 minutes. It lists draft releases tagged vX.Y.Z whose report on main is
   missing or out of date, and writes them, with the draft's Estimator commit (from its Linux AppImage) and the
   previous Latest's Estimator commit, to cut-check-requests.json on the cut-check-requests branch.
2. The systemd user timer takeoffpal-cut-check.timer on apartmentserver runs .github/cut_check_pipeline.py as tim.
   For each request it runs cut_check.py and pushes branch cut-check/<tag>-<candidate8>-<previous8> with only the
   two report files. It never force-pushes.
3. cut-check-report.yml, every 15 minutes from main, opens a PR for each report branch and merges it when the branch
   changes only those two regular files, main's check_cut_check.py accepts the report, and the report matches a
   current request.
4. Ship's fresh-install E2E record step runs check_cut_check.py on every platform leg before publish.

## How the review runs

The generator reads Git objects without checking them out. It uses the E2E customer paths,
plus site media and bundled legal text. The private input has a candidate UI inventory,
changed paths, protected names and a diff including deletions. An empty UI diff still goes
to Neon. No app checkout or release credentials are passed to the model.

cut_check.py runs agy with --model gemini-4-neon-xhigh --mode plan as the signed-in apartmentserver
user tim, the same way the other Neon reviews run, with read-only permissions (it may only read
changes.diff). PR CI runs local tests with a stub. CUT_CHECK_MODEL_CMD is for tests only. It marks the
result model_mode=test, which Ship rejects.

When Ship cannot read the previous Latest's Estimator commit from its tag (v5.2.0 and earlier), it reads it
from that release's published Linux AppImage. If neither works, Ship blocks.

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
