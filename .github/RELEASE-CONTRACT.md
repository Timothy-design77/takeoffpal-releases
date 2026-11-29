# Release contract: one frozen candidate from draft to Latest

Shared by L5 (signing, Ship), L14 (release preflight, PR #12), L7 (the release) and L12 (the owner-controlled update
signer). Ship refuses anything that does not meet it. Nothing here is optional because a secret or variable is missing.

## Order

1. **Stage.** A draft `v<version>-<commit8>` holds only the unsigned `TakeoffPal-Setup.exe`, `TakeoffPal-Mac-arm64.zip`,
   `TakeoffPal-Linux-x86_64.AppImage` and their `.sha256` files. No `latest.json`.
2. **Platform signing** (`signing` environment, Tim approves each run): `windows-sign.yml` with `setup_sha256`,
   `mac-dmg.yml` with `zip_sha256`. Each refuses a draft that already holds a note.
3. **Release preflight** (`release-preflight.yml`, L14) on the signed draft, dispatched from `main`. It must upload an
   artifact named **`release-preflight`** containing **`preflight-result.json`**, and only when every check passed:
   ```json
   {"result": "pass", "tag": "<tag>", "releases_sha": "<github.sha of the preflight run>",
    "estimator_commit": "<full 40-hex commit the tag names, verified on combo/v5.2.0>",
    "assets": {"TakeoffPal-Setup.exe": "<sha256>", "TakeoffPal-Setup.exe.sha256": "<sha256>",
               "TakeoffPal-Mac-arm64.dmg": "...", "TakeoffPal-Mac-arm64.dmg.sha256": "...",
               "TakeoffPal-Linux-x86_64.AppImage": "...", "TakeoffPal-Linux-x86_64.AppImage.sha256": "..."}}
   ```
   `assets` are GitHub's own digests (`gh release view --json assets`, `digest`) of the six files at preflight time.
4. **Update note**, signed over exactly those installer digests and that full commit, by the update signer:
   - the **owner-controlled AWS signer** (L12): it independently re-verifies the preflight run and the draft digests
     and records Tim's hardware-key approval of the digests before signing; or
   - before it exists, the **owner-only legacy path** for one approved pre-bridge release (signing/TIM-STEPS.md): Tim
     signs on his own computer from the offline legacy key, after checking the digests himself. The legacy key never
     goes into CI or a bot's hands.
   The note (`latest.json`, `latest.json.sig`) is uploaded to the draft. Nothing else changes on the draft after this.
5. **Ship** (`ship.yml -f tag=<tag> -f preflight_run_id=<id>`):
   - `candidate` freezes GitHub's digests of all eight assets and binds the preflight run: workflow file
     `.github/workflows/release-preflight.yml`, `workflow_dispatch`, `main`, **the same releases commit as this Ship
     run**, completed/success, result for this tag, full commit matching the tag, the same six digests.
   - Each check leg tests exactly the frozen installer and records its digest and whether it verified a signature.
     The checks never read the note.
   - `publish` downloads all eight again and requires: the frozen digests; each installer = its leg's verified
     file = its sidecar; the note signed by `.github/update-public-key.txt`; an integer sequence above the current
     Latest's (read failures are errors); per entry exactly `commit`/`url`/`bytes`/`sha256`, the tag's URL, integer
     bytes in the client's range equal to the size, the verified digest, and **the preflight's full commit**; a `mac`
     entry only if the macOS leg verified a signed, notarized DMG. GitHub's digests are compared again right before and
     right after publishing.

Any changed digest, a new main commit, or an interrupted run means a fresh candidate: new preflight, new Ship run.

## Unsigned releases

Only under `signing-policy.json` `"optional"` **and** an `unsigned_exceptions` entry naming that exact tag and that
installer's SHA-256 (Tim's approval for one release, in a reviewed commit). `"required"` (with the pinned Windows
thumbprints / Apple Team ID) is set in the same reviewed change that promotes the first signed release of a platform.

## What L14's PR #12 must add for Ship to accept it

- Upload the `release-preflight` artifact above on success only (never on failure), from a run dispatched on `main`.
- Fail, not skip, when `QUALIFIED_MODELS_PUBLIC_KEY` is set and the signature file is missing.
- Remove the committed `__pycache__` file.
