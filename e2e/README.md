# Fresh-install E2E records

Ship requires a passing record for every desktop build, including changes outside the front end. A real person, or a
screen-work session on a real machine, installs the exact draft installer as a new customer would and records it.

One folder per release tag, one record per platform (`windows`, `macos`, `linux`), screenshots beside it:

```
e2e/v5.3.0/macos.json
e2e/v5.3.0/macos-download.png ...
```

```json
{
  "installer_sha256": "<sha256 of the draft's installer, from its .sha256 file>",
  "fresh_install": true,
  "upgrade_from": "5.2.0",
  "used_workarounds": false,
  "result": "pass",
  "machine": "<a real machine and a fresh user account, never a CI runner>",
  "tester": "<who ran it>",
  "date": "YYYY-MM-DD",
  "steps": {
    "download": {"result": "pass", "screenshot": "macos-download.png"},
    "install": {"result": "pass", "screenshot": "macos-install.png"},
    "open": {"result": "pass", "screenshot": "macos-open.png"},
    "sign_in": {"result": "pass", "screenshot": "macos-sign_in.png"},
    "paste_right_click": {"result": "pass", "screenshot": "macos-paste_right_click.png"},
    "plan_upload": {"result": "pass", "screenshot": "macos-plan_upload.png"},
    "save_reopen": {"result": "pass", "screenshot": "macos-save_reopen.png"},
    "chat_start": {"result": "pass", "screenshot": "macos-chat.png"},
    "retry_start": {"result": "pass", "screenshot": "macos-retry.png"},
    "copy_paste": {"result": "pass", "screenshot": "macos-copy.png"},
    "bug_report": {"result": "pass", "screenshot": "macos-bug_report.png", "report_id": "<fresh receipt>"},
    "single_instance": {"result": "pass", "screenshot": "macos-reopen.png"},
    "wheel_trackpad": {"result": "pass", "screenshot": "macos-zoom.png"},
    "upgrade_chat_start": {"result": "pass", "screenshot": "macos-upgrade-chat.png"},
    "upgrade_retry_start": {"result": "pass", "screenshot": "macos-upgrade-retry.png"},
    "upgrade_copy_paste": {"result": "pass", "screenshot": "macos-upgrade-copy.png"},
    "upgrade_bug_report": {"result": "pass", "screenshot": "macos-upgrade-report.png", "report_id": "<upgrade receipt>"},
    "upgrade_single_instance": {"result": "pass", "screenshot": "macos-upgrade-reopen.png"},
    "upgrade_wheel_trackpad": {"result": "pass", "screenshot": "macos-upgrade-zoom.png"}
  }
}
```

Use the same installer for both scenarios and a separate screenshot for each step. Accept the terms and usage
consent. Repeat the following steps after upgrading from the previous version (5.2.0 for 5.2.1), with the
`upgrade_` prefix and a different receipt.

- `chat_start`: connect a model and start a takeoff from chat.
- `retry_start`: force a failed start and use **Start takeoff again**.
- `copy_paste`: copy a chat reply and paste it.
- `single_instance`: quit, reopen, force-quit and reopen. Check a second launch focuses the only copy.
- `wheel_trackpad` (Mac only): zoom with the mouse wheel and trackpad. Check panning separately.
- `bug_report`: submit a test bug offline, reconnect and confirm automatic delivery. Save a
  screenshot of the receipt and copy its 32 lowercase hexadecimal characters into `report_id`. A local folder name,
  a queued copy or a status without a receipt does not count.

Keep the original fresh-install steps as well.

- `download`: the exact draft installer (Latest is still the old build), in a browser on the fresh machine, so the
  system treats it as a customer's download (on a Mac, quarantine applies).
- `install` and `open`: only what the install page tells a customer to do. Any Terminal command, `xattr`, right-click
  Open, or settings change the customer is not told to make means `used_workarounds: true`, and Ship refuses it.
- `sign_in`: with a real key or account.
- `paste_right_click`: copy then paste through the right-click menu.
- `plan_upload`: a real plan PDF through the real file picker, from a folder the app was not started from.
- `save_reopen`: save a job, quit, reopen the app and the job.

## The website (`web`)

A pull request into Estimator's `site/legal-pages-live` (what Vercel serves as takeoffpal.com) that changes what a
customer sees (the `web` paths in `.github/check-e2e-record.py`) needs `e2e/<tree>/web.json` in that PR, where
`<tree>` is `git rev-parse HEAD:site` at the PR's head, so committing the record does not change what it covers. Its
required check, Site E2E record, runs this checker. Same fields as above, except `preview_url` (the PR's deployed Vercel
preview, `https://...`) replaces `installer_sha256`, `fresh_install` means a new browser profile, and the steps, in a
real browser on that preview, are:

- `open_preview`: the home page and every changed page.
- `sign_up`: the real sign-up form shows "Thanks, we got your registration" (lead-only sign-up, Tim Dec 12 2026 10:23 PM CT; no key email).
- `accept_terms`: the terms as a customer accepts them.
- `download`: a Download button on /download starts the download (not tied to sign-up).
