# Installed-build E2E proof, pre-release channel, and Ship gate

Every desktop release (`windows`, `macos`, `linux`) requires independent installed-build proof here before it can reach human testers (`prerelease.yml`) or public customers (`ship.yml`).

## Airgap rules
1. **Build agents never test or publish.** `build.yml` runs in the read-only `build` environment, outputs a draft `build-<commit8>`, and triggers automatic 3-OS hosted preflight (`install-test.yml`).
2. **Test agents run on separate clean VMs** — never on GitHub-hosted runners and never as the same identity as `builder`:
   - Windows: MSI KVM snapshots (`tp-pristine-win11`, `tp-upgrade-win11`)
   - Linux: MSI clean profile (`tp-e2e`)
   - macOS: MacBook Air clean Tart VMs (`tp-pristine-mac`, `tp-upgrade-mac`)
3. **Pre-release channel (`prerelease.yml`)** publishes verified candidates as `test-vX.Y.Z-rcN` (`prerelease: true`, never `Latest`, never `latest.json`) for Tim and human pilot testers.
4. **Only `ship.yml` (`environment: ship`, Tim's approval)** pushes `vX.Y.Z` tags and publishes `Latest`. `rollback.yml` restores a prior published `vX.Y.Z` as `Latest` in under 30 seconds.

## Record format

One folder per target release tag, one record per desktop OS, with a distinct PNG/JPEG/WebP screenshot beside it for every step:

```text
e2e/v5.3.0/windows.json   e2e/v5.3.0/windows-download.png ...
e2e/v5.3.0/macos.json     e2e/v5.3.0/macos-download.png ...
e2e/v5.3.0/linux.json     e2e/v5.3.0/linux-download.png ...
```

Generate the standard 3-sheet mixed-trade PDF fixture (`A1.1`, `E1.1`, `M1.1`) on each test VM:

```bash
python3 e2e/make_mixed_fixture.py mixed-trade-plan.pdf
```

Record schema:

```json
{
  "installer_sha256": "<64-hex sha256 of the exact candidate installer>",
  "estimator_commit": "<40-hex source_commit from build-manifest.json>",
  "previous_version": "<current public Latest X.Y.Z before this release>",
  "fresh_install": true,
  "used_workarounds": false,
  "result": "pass",
  "builder": "github-build-yml",
  "tester": "msi-kvm-e2e-agent",
  "machine": "MSI Win11 KVM (tp-pristine-win11 + tp-upgrade-win11)",
  "date": "YYYY-MM-DD",
  "steps": {
    "download": {"result": "pass", "screenshot": "windows-download.png"},
    "install_open": {"result": "pass", "screenshot": "windows-install_open.png"},
    "unlock_and_signin": {"result": "pass", "ai_provider": "chatgpt", "screenshot": "windows-unlock_and_signin.png"},
    "mixed_takeoff": {
      "result": "pass",
      "mixed_trade_pdf": true,
      "non_e_sheet_included": true,
      "sheets_total": 3,
      "ai_marks_placed": 5,
      "screenshot": "windows-mixed_takeoff.png"
    },
    "failed_start_retry": {"result": "pass", "screenshot": "windows-failed_start_retry.png"},
    "copy_paste": {"result": "pass", "screenshot": "windows-copy_paste.png"},
    "bug_report": {"result": "pass", "report_id": "<32-hex fresh server receipt>", "screenshot": "windows-bug_report.png"},
    "save_quit_reopen": {"result": "pass", "screenshot": "windows-save_quit_reopen.png"},
    "upgrade_from_previous": {"result": "pass", "report_id": "<32-hex upgrade server receipt>", "screenshot": "windows-upgrade_from_previous.png"},
    "rollback": {"result": "pass", "screenshot": "windows-rollback.png"}
  }
}
```

On `macos`, also include `"wheel_trackpad": {"result": "pass", "screenshot": "macos-wheel_trackpad.png"}`.

### What each step proves
- `download`: real browser download of the exact candidate (quarantine / Mark-of-the-Web intact).
- `install_open`: customer install only (`used_workarounds: false`), opens in its own window, second launch focuses the single copy.
- `unlock_and_signin`: license unlock AND real AI provider connection (`ai_provider`), models auto-discovered without opening Settings.
- `mixed_takeoff`: upload the 3-sheet mixed-trade PDF (`A1.1`, `E1.1`, `M1.1`), confirm non-`E` sheets are not auto-skipped and a real AI takeoff places priced marks.
- `failed_start_retry`: force a refused/failed start, confirm inline recovery and **Start takeoff again** succeed.
- `copy_paste`: copy a chat reply to the real OS clipboard and right-click paste.
- `bug_report`: submit a test bug report offline, reconnect, verify in-app screenshot capture (200) and copy the 32-hex server `report_id`.
- `save_quit_reopen`: save the job, quit and force-quit cleanly (zero stray processes), reopen from the app launcher and verify marks/totals match with zero `frontend_error`.
- `upgrade_from_previous`: on the prior `Latest` snapshot (`previous_version`), update to this candidate, verify saved jobs stay intact, models auto-refresh, a real AI takeoff and retry work, and a fresh bug report returns a distinct 32-hex `report_id`.
- `rollback`: roll back from this candidate to `previous_version` and verify the prior version opens with saved jobs and settings intact.
- `wheel_trackpad` (macOS only): mouse wheel zooms without panning/scrolling at slow and fast speeds; trackpad pinch/pan still works.

## The website (`web`)

A pull request into Estimator's `site/legal-pages-live` that changes customer-visible files (`WEB_FRONTEND` in `.github/check-e2e-record.py`) needs `e2e/<tree>/web.json`, where `<tree>` is `git rev-parse HEAD:site`. Same top-level fields except `preview_url` (`https://...`) replaces `installer_sha256`, `fresh_install` means a new browser profile, and steps are `open_preview`, `sign_up`, `accept_terms`, and `download`.
