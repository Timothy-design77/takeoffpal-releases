# Hardened Installed-Build E2E Records (Airgapped & Private)

Every desktop release (`windows`, `macos`, `linux`) requires independent installed-build E2E proof tied to the exact
installer SHA-256 and Estimator commit before `prerelease.yml` stages a private human-tester RC draft (`rc-vX.Y.Z-N`),
and additionally requires `human-signoff.json` bound to that RC draft and all three final installer hashes before
`ship.yml` presents the pre-approval brief and publishes `Latest`.

## Privacy boundary: where proof lives

`takeoffpal-releases` is a **public** repository. **Never commit desktop E2E records, screenshots, tester machine
details, or server receipt IDs here.** Store them in the **private `Timothy-design77/Estimator` repository** under
`e2e/<tag>/` (on `combo/v5.2.0`):

```
Estimator/e2e/v5.3.0/windows.json
Estimator/e2e/v5.3.0/macos.json
Estimator/e2e/v5.3.0/linux.json
Estimator/e2e/v5.3.0/human-signoff.json
Estimator/e2e/v5.3.0/<platform>-<step>.png ...
```

`prerelease.yml` and `ship.yml` read `e2e/<tag>/` from their read-only clone of private `Estimator` and write only
public-safe pass counts and installer SHA-256s to public workflow logs.

## Airgap rules

- `builder` and `tester` must be separate identities (`builder != tester`).
- Neither `tester` nor `machine` may be a GitHub-hosted CI or build runner.
- `human-signoff.json`'s `reviewer` must be distinct from both `builder` and `tester`.
- Every step must attach a distinct, readable PNG, JPEG, or WebP screenshot (`>= 64x64`, structurally decoded and CRC/EOF-checked; no symlinks, no path traversal, no duplicate image bytes).
- `previous_version` must be strictly older than `<tag>` and must match the actual current public `Latest`.

## Required desktop steps (10 on Windows & Linux; 11 on macOS)

Generate the 3-sheet mixed-trade test PDF (`A1.1`, `E1.1`, `M1.1`) with:

```bash
python e2e/make_mixed_fixture.py /tmp/mixed-trade-plan.pdf
```

1. `download`: exact candidate installer downloaded as a customer would.
2. `install_open`: installed and opened without workarounds (`used_workarounds: false`).
3. `unlock_and_signin`: license unlocked **and** AI provider signed in (`ai_provider` required).
4. `mixed_takeoff`: real AI takeoff on a mixed-trade PDF (`mixed_trade_pdf: true`, `non_e_sheet_included: true`, `sheets_total >= 2`, `ai_marks_placed >= 1`).
5. `failed_start_retry`: failed takeoff start handled cleanly and retried to success.
6. `copy_paste`: copy and paste works in the app window.
7. `bug_report`: real bug report sent from the fresh install with confirmed server receipt (`report_id`, `report_http_status` 200/201, UTC `report_received_at`, `server_receipt_confirmed: true`).
8. `save_quit_reopen`: save job, quit cleanly, reopen app and saved job with counts intact (include folder-recovery & export checks when touched).
9. `upgrade_from_previous`: install actual older `Latest` (`upgraded_from == previous_version`), upgrade in-place to candidate (`upgraded_to == target`), confirm saved job intact and a second distinct confirmed server receipt.
10. `rollback`: restore previous version and verify prior saved job opens cleanly.
11. `wheel_trackpad` (**macOS only**): mouse wheel and trackpad zoom/pan smooth inside the app window.

## Platform record schema (`Estimator/e2e/<tag>/<platform>.json`)

```json
{
  "installer_sha256": "<64-char sha256 from .sha256 sidecar>",
  "estimator_commit": "<40-char Estimator commit from build-manifest.json>",
  "previous_version": "5.2.0",
  "fresh_install": true,
  "used_workarounds": false,
  "result": "pass",
  "builder": "github-build-yml",
  "tester": "mac-tart-e2e-agent",
  "machine": "MacBook Air Tart VM (pristine + upgrade snapshots)",
  "date": "2026-12-16",
  "steps": {
    "download": {"result": "pass", "screenshot": "macos-download.png"},
    "install_open": {"result": "pass", "screenshot": "macos-install_open.png"},
    "unlock_and_signin": {"result": "pass", "screenshot": "macos-unlock_and_signin.png", "ai_provider": "chatgpt"},
    "mixed_takeoff": {
      "result": "pass",
      "screenshot": "macos-mixed_takeoff.png",
      "mixed_trade_pdf": true,
      "non_e_sheet_included": true,
      "sheets_total": 3,
      "ai_marks_placed": 4
    },
    "failed_start_retry": {"result": "pass", "screenshot": "macos-failed_start_retry.png"},
    "copy_paste": {"result": "pass", "screenshot": "macos-copy_paste.png"},
    "bug_report": {
      "result": "pass",
      "screenshot": "macos-bug_report.png",
      "report_id": "8f3c2e19a47b60d2c5e81f43a9b72d01",
      "report_http_status": 200,
      "report_received_at": "2026-12-16T14:22:10Z",
      "server_receipt_confirmed": true
    },
    "save_quit_reopen": {"result": "pass", "screenshot": "macos-save_quit_reopen.png"},
    "upgrade_from_previous": {
      "result": "pass",
      "screenshot": "macos-upgrade_from_previous.png",
      "upgraded_from": "5.2.0",
      "upgraded_to": "5.3.0",
      "report_id": "4c91d7b0e28a53f61b0e7d4a8c29f6e3",
      "report_http_status": 200,
      "report_received_at": "2026-12-16T14:35:44Z",
      "server_receipt_confirmed": true
    },
    "rollback": {"result": "pass", "screenshot": "macos-rollback.png"},
    "wheel_trackpad": {"result": "pass", "screenshot": "macos-wheel_trackpad.png"}
  }
}
```

## Human RC sign-off schema (`Estimator/e2e/<tag>/human-signoff.json`)

Required by `ship.yml` before Tim approves `publish`:

```json
{
  "rc_tag": "rc-v5.3.0-1",
  "estimator_commit": "<40-char Estimator commit>",
  "installer_sha256": {
    "windows": "<64-char sha256 of TakeoffPal-Setup.exe>",
    "macos": "<64-char sha256 of TakeoffPal-Mac-arm64.dmg>",
    "linux": "<64-char sha256 of TakeoffPal-Linux-x86_64.AppImage>"
  },
  "reviewer": "<human tester / Tim>",
  "result": "pass",
  "date": "2026-12-16",
  "notes": "Installed RC draft on Windows and macOS, verified AI takeoff, copy/paste, and saved job reopen."
}
```

## The website (`web`)

Pull requests into Estimator's `site/legal-pages-live` that touch `WEB_FRONTEND` paths still commit
`e2e/<tree>/web.json` with readable screenshots (`open_preview`, `sign_up`, `accept_terms`, `download`).
