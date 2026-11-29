`sign-one.ps1` is the NSIS `!uninstfinalize` hook that signs the uninstaller
while `windows-sign.yml` rebuilds Setup.exe.

The NSIS script and its helpers are not copied here. `windows-sign.yml` reads
Estimator's `ship/windows` at the exact commit the draft was built from (the
tag's `-<commit8>`, which must be on `combo/v5.2.0`), so the signed Setup.exe
is always wrapped by the same script as the unsigned one it replaces. Until
Nov 29 a copy from `b8d77e98` sat here and had already drifted from Estimator.
