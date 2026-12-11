# Fresh-install E2E records

For every desktop release, Ship requires passing records for Windows, macOS and Linux. A real person or visible
screen-work session on each real machine installs the exact draft as a new customer would. Hosted tests are
supporting evidence, not a substitute.

One folder per release tag, one record per platform (`windows`, `macos`, `linux`), screenshots beside it:

```
e2e/v5.3.0/macos.json
e2e/v5.3.0/macos-download.png ...
```

```json
{
  "installer_sha256": "<sha256 of the draft's installer, from its .sha256 file>",
  "fresh_install": true,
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
    "sign_in_return": {"result": "pass", "screenshot": "macos-sign_in_return.png"},
    "paste_right_click": {"result": "pass", "screenshot": "macos-paste_right_click.png"},
    "library_ready": {"result": "pass", "screenshot": "macos-library_ready.png"},
    "folder_access": {"result": "pass", "screenshot": "macos-folder_access.png"},
    "folder_denied_recovery": {"result": "pass", "screenshot": "macos-folder_denied_recovery.png"},
    "plan_upload": {"result": "pass", "screenshot": "macos-plan_upload.png"},
    "plan_drop": {"result": "pass", "screenshot": "macos-plan_drop.png"},
    "estimate_review": {"result": "pass", "screenshot": "macos-estimate_review.png"},
    "save_reopen": {"result": "pass", "screenshot": "macos-save_reopen.png"},
    "export": {"result": "pass", "screenshot": "macos-export.png"}
  }
}
```

- `download`: the exact draft installer (Latest is still the old build), in a browser on the fresh machine, so the
  system treats it as a customer's download (on a Mac, quarantine applies).
- `install` and `open`: only what the install page tells a customer to do. Any Terminal command, `xattr`, right-click
  Open, or settings change the customer is not told to make means `used_workarounds: true`, and Ship refuses it.
- `sign_in`: use an authorized test key or account; keep credentials out of proof.
- `sign_in_return`: finish browser sign-in with the app open. Verify return to the same app window/job without
  a manual app switch or a second instance. Report any normal confirmation step in the evidence.
- `paste_right_click`: copy then paste through the right-click menu.
- `library_ready`: find and select a known shipped item through the visible library; check it after reopening.
- `folder_access`: open a fixture from its folder and save through the normal allowed flow. Use the native prompt
  on platforms that show one.
- `folder_denied_recovery`: use a protected test folder, decline access where prompted, and verify cancel creates
  no job and the normal fallback can save. Do not weaken system protections or touch customer data.
- `plan_upload`: import a fixture PDF through the native picker from a folder the app was not started from.
- `plan_drop`: drag a fixture PDF from the file manager into the app and verify the separate job opens.
- `estimate_review`: follow visible labels through the estimator pages and review known test marks, quantities and totals.
- `save_reopen`: save a job, quit, reopen the app and the job.
- `export`: export and open the actual output to verify that plans, counts and marks survived.
- Use non-sensitive fixtures and redact proof before commit. Failures, blocked cases and workarounds are not passing records.

## The website (`web`)

A pull request into Estimator's `site/legal-pages-live` (what Vercel serves as takeoffpal.com) that changes what a
customer sees (the `web` paths in `.github/check-e2e-record.py`) needs `e2e/<tree>/web.json` in that PR, where
`<tree>` is `git rev-parse HEAD:site` at the PR's head, so committing the record does not change what it covers. Its
required check, Site E2E record, runs this checker. Same fields as above, except `preview_url` (the PR's deployed Vercel
preview, `https://...`) replaces `installer_sha256`, `fresh_install` means a new browser profile, and the steps, in a
real browser on that preview, are:

- `open_preview`: the home page and every changed page.
- `sign_up`: the real sign-up form, then the confirm email's link.
- `accept_terms`: the terms as a customer accepts them.
- `download`: the download link a customer gets starts the download.
