# Hardened Installed-Build E2E Records (Airgapped, Authenticated & Private)

Every desktop release (`windows`, `macos`, `linux`) requires cryptographically authenticated, git-tracked
independent VM E2E proof tied to the exact installer SHA-256, packaged version, and Estimator commit before
`prerelease.yml` stages a private human-tester RC draft (`rc-vX.Y.Z-N`), and additionally requires an
Ed25519-signed `human-signoff.json` bound to that RC draft and all three final installer hashes before `ship.yml`
posts the pre-approval brief and publishes `Latest`.

## Privacy boundary: where proof lives

`takeoffpal-releases` is a **public** repository. **Never commit desktop E2E records, screenshots, tester machine
details, or private intake paths here.** Store them in the **private `Timothy-design77/Estimator` repository** under
`e2e/<tag>/` (on `combo/v5.2.0`):

```
Estimator/e2e/v5.3.0/windows.json       + windows.json.sig
Estimator/e2e/v5.3.0/macos.json         + macos.json.sig
Estimator/e2e/v5.3.0/linux.json         + linux.json.sig
Estimator/e2e/v5.3.0/human-signoff.json + human-signoff.json.sig
Estimator/e2e/v5.3.0/<platform>-<step>.png ...
Estimator/e2e/v5.3.0/<platform>-intake-fresh.png, <platform>-intake-upgrade.png
```

- `prerelease.yml` and `ship.yml` pin **one** private `evidence_commit` across all 3 OS legs, verify git history
  order (`build_commit < vm_e2e_commit < human_signoff_commit`), and redact all private fields from error output and
  public workflow summaries.
- Hosted preflight screenshots/logs (`proof-encrypted-<os>`) are encrypted with `HANDOFF_PUBLIC_KEY` before upload.

## Authentication & airgap rules

- Generate disjoint Ed25519 keys with `.github/sign-e2e.py key <file>` and record ONLY the public keys in
  `.github/signing-policy.json` under `e2e_tester_keys` (VM agents) and `human_reviewer_keys` (human reviewers).
  `check-e2e-record.py` fails closed while either key map is empty or if any identity/key overlaps.
- Sign each record with `.github/sign-e2e.py sign <file.json> --key <private-key-file>`.
- Every step screenshot (and each private intake confirmation screenshot) must be fully pixel-decoded by Pillow
  (`>= 64x64`, PNG/JPEG/WebP), git-tracked, distinct across all steps, and bound by `screenshot_sha256`.
- Packaged app version in `build-manifest.json` (and `pyproject.toml` / macOS `Info.plist`) must equal `<tag>`.
- `previous_version` must be strictly older than `<tag>` and match the actual current public `Latest`.

## Required desktop steps (10 on Windows & Linux; 11 on macOS)

Generate the 3-sheet mixed-trade test PDF (`A1.1`, `E1.1`, `M1.1`) with:

```bash
python e2e/make_mixed_fixture.py /tmp/mixed-trade-plan.pdf
```

1. `download`: exact candidate installer downloaded as a customer would.
2. `install_open`: installed and opened without workarounds (`used_workarounds: false`).
3. `unlock_and_signin`: license unlocked **and** AI provider signed in (`ai_provider` required).
4. `mixed_takeoff`: real AI takeoff on a mixed-trade PDF uploaded through the **real OS file picker from another folder** (`real_file_picker_other_folder: true`, `mixed_trade_pdf: true`, `non_e_sheet_included: true`, `sheets_total >= 2`, `ai_marks_placed >= 1`).
5. `failed_start_retry`: failed takeoff start handled cleanly and retried to success.
6. `copy_paste`: copy and paste through the **right-click context menu** (`right_click_paste: true`).
7. `bug_report`: real bug report sent from the fresh install (HTTP `201` per `feedback.py` / `site/api/report.py`) and confirmed in private Vercel Blob storage (`intake_blob_path: "reports/YYYYMMDD-HHMMSS-<16-hex>.zip"`, UTC `report_received_at` matching blob timestamp, `server_receipt_confirmed: true`, plus `intake_evidence_screenshot` + `intake_evidence_screenshot_sha256`).
8. `save_quit_reopen`: save job, quit cleanly, reopen app and saved job with counts intact (include folder-recovery & export checks when touched).
9. `upgrade_from_previous`: install actual older `Latest` (`upgraded_from == previous_version`), upgrade in-place to candidate (`upgraded_to == target`), confirm saved job intact and a second distinct confirmed private Blob arrival (`intake_blob_path`, HTTP `201`, `intake_evidence_screenshot`).
10. `rollback`: restore previous version and verify prior saved job opens cleanly.
11. `wheel_trackpad` (**macOS only**): mouse wheel and trackpad zoom/pan smooth inside the app window.

## Platform record schema (`Estimator/e2e/<tag>/<platform>.json` + `.sig`)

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
    "download": {"result": "pass", "screenshot": "macos-download.png", "screenshot_sha256": "<64-hex>"},
    "install_open": {"result": "pass", "screenshot": "macos-install_open.png", "screenshot_sha256": "<64-hex>"},
    "unlock_and_signin": {"result": "pass", "screenshot": "macos-unlock_and_signin.png", "screenshot_sha256": "<64-hex>", "ai_provider": "chatgpt"},
    "mixed_takeoff": {
      "result": "pass",
      "screenshot": "macos-mixed_takeoff.png",
      "screenshot_sha256": "<64-hex>",
      "mixed_trade_pdf": true,
      "non_e_sheet_included": true,
      "real_file_picker_other_folder": true,
      "sheets_total": 3,
      "ai_marks_placed": 4
    },
    "failed_start_retry": {"result": "pass", "screenshot": "macos-failed_start_retry.png", "screenshot_sha256": "<64-hex>"},
    "copy_paste": {"result": "pass", "screenshot": "macos-copy_paste.png", "screenshot_sha256": "<64-hex>", "right_click_paste": true},
    "bug_report": {
      "result": "pass",
      "screenshot": "macos-bug_report.png",
      "screenshot_sha256": "<64-hex>",
      "intake_blob_path": "reports/20261216-142210-8f3c2e19a47b60d2.zip",
      "report_http_status": 201,
      "report_received_at": "2026-12-16T14:22:10Z",
      "server_receipt_confirmed": true,
      "intake_evidence_screenshot": "macos-intake-fresh.png",
      "intake_evidence_screenshot_sha256": "<64-hex>"
    },
    "save_quit_reopen": {"result": "pass", "screenshot": "macos-save_quit_reopen.png", "screenshot_sha256": "<64-hex>"},
    "upgrade_from_previous": {
      "result": "pass",
      "screenshot": "macos-upgrade_from_previous.png",
      "screenshot_sha256": "<64-hex>",
      "upgraded_from": "5.2.0",
      "upgraded_to": "5.3.0",
      "intake_blob_path": "reports/20261216-143544-4c91d7b0e28a53f6.zip",
      "report_http_status": 201,
      "report_received_at": "2026-12-16T14:35:44Z",
      "server_receipt_confirmed": true,
      "intake_evidence_screenshot": "macos-intake-upgrade.png",
      "intake_evidence_screenshot_sha256": "<64-hex>"
    },
    "rollback": {"result": "pass", "screenshot": "macos-rollback.png", "screenshot_sha256": "<64-hex>"},
    "wheel_trackpad": {"result": "pass", "screenshot": "macos-wheel_trackpad.png", "screenshot_sha256": "<64-hex>"}
  }
}
```

## Human RC sign-off schema (`Estimator/e2e/<tag>/human-signoff.json` + `.sig`)

Required by `ship.yml` (committed separately after automated VM E2E and signed with a key in `human_reviewer_keys`):

```json
{
  "rc_tag": "rc-v5.3.0-1",
  "estimator_commit": "<40-char Estimator commit>",
  "installer_sha256": {
    "windows": "<64-char sha256 of TakeoffPal-Setup.exe>",
    "macos": "<64-char sha256 of TakeoffPal-Mac-arm64.dmg>",
    "linux": "<64-char sha256 of TakeoffPal-Linux-x86_64.AppImage>"
  },
  "reviewer": "Timothy-design77",
  "result": "pass",
  "date": "2026-12-16",
  "notes": "Installed RC draft on Windows and macOS, verified AI takeoff, right-click paste, and saved job reopen."
}
```

## The website (`web`)

Pull requests into Estimator's `site/legal-pages-live` that touch `WEB_FRONTEND` paths commit `e2e/<tree>/web.json`
with readable screenshots (`open_preview`, `sign_up`, `accept_terms`, `download`).
