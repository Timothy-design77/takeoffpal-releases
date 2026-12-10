# Fresh-install E2E records

Ship publishes an installer whose platform's front end changed since the last Latest release only with a passing
record here (`.github/check-e2e-record.py` lists which Estimator paths count for which platform). A real person, or a
screen-work session on a real machine, installs the exact draft installer as a new customer would and records it.

One folder per release tag, one record per platform (`windows`, `macos`, `linux`), screenshots beside it
(plain `.png` or `.jpg` names in the same folder):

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
    "paste_right_click": {"result": "pass", "screenshot": "macos-paste_right_click.png"},
    "plan_upload": {"result": "pass", "screenshot": "macos-plan_upload.png"},
    "save_reopen": {"result": "pass", "screenshot": "macos-save_reopen.png"}
  }
}
```

- `download`: the exact draft installer (Latest is still the old build), in a browser on the fresh machine, so the
  system treats it as a customer's download (on a Mac, quarantine applies).
- `install` and `open`: only what the install page tells a customer to do. Any Terminal command, `xattr`, right-click
  Open, or settings change the customer is not told to make means `used_workarounds: true`, and Ship refuses it.
- `sign_in`: with a real key or account.
- `paste_right_click`: copy then paste through the right-click menu.
- `plan_upload`: a real plan PDF through the real file picker, from a folder the app was not started from.
- `save_reopen`: save a job, quit, reopen the app and the job.
