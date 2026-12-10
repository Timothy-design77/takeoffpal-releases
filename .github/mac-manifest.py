#!/usr/bin/env python3
"""The Mac bundle's build-manifest.json around signing (sign-and-notarize-mac.sh). Estimator's release gate mounts the
final DMG and requires every file under Contents/Resources/bundle to match this manifest, and codesign rewrites each
Mach-O it signs, so the manifest must be refreshed for exactly those files before the app is sealed.

  mac-manifest.py check <bundle>
      before signing: the pristine bundle is exactly its manifest (every listed file present with its size and SHA-256,
      nothing unlisted).
  mac-manifest.py refresh <bundle> <signed-list>
      after signing the Mach-O files and before signing the app: every file still listed and nothing added; a file whose
      bytes changed must be one named in <signed-list> (one path per line); those entries get their new size and
      SHA-256. Any other change is an error.
"""
import hashlib
import json
import sys
from pathlib import Path

MANIFEST = "build-manifest.json"


def fail(message):
    print(f"mac-manifest: {message}", file=sys.stderr)
    raise SystemExit(1)


def record(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return {"bytes": path.stat().st_size, "sha256": digest.hexdigest()}


def load(bundle):
    try:
        manifest = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
        files = manifest["files"]
        assert isinstance(files, dict)
    except (OSError, ValueError, KeyError, AssertionError):
        fail(f"{bundle / MANIFEST} is missing or has no files object")
    present = {p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file() and p.name != MANIFEST}
    missing, extra = sorted(set(files) - present), sorted(present - set(files))
    if missing or extra:
        fail(f"the bundle is not its manifest: missing {missing[:5]}, unlisted {extra[:5]}")
    return manifest, files


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("check", "refresh"):
        fail("usage: mac-manifest.py check <bundle> | refresh <bundle> <signed-list>")
    bundle = Path(sys.argv[2])
    manifest, files = load(bundle)
    changed = [name for name, entry in files.items()
               if not isinstance(entry, dict) or record(bundle / name) != {k: entry.get(k) for k in ("bytes", "sha256")}]
    if sys.argv[1] == "check":
        if changed:
            fail(f"the pristine bundle differs from its manifest: {changed[:5]}")
        print(f"mac-manifest: pristine bundle matches its manifest ({len(files)} files)")
        return
    if len(sys.argv) != 4:
        fail("usage: mac-manifest.py refresh <bundle> <signed-list>")
    signed = set()
    for line in Path(sys.argv[3]).read_text(encoding="utf-8").splitlines():
        if line.strip():
            path = Path(line)
            try:
                signed.add(path.resolve().relative_to(bundle.resolve()).as_posix())
            except ValueError:
                pass  # signed outside the bundle (the app's own executable): not in this manifest
    unexpected = sorted(set(changed) - signed)
    if unexpected:
        fail(f"files changed that signing should not have changed: {unexpected[:5]}")
    for name in changed:
        files[name] = {**files[name], **record(bundle / name)}
    (bundle / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"mac-manifest: refreshed {len(changed)} signed files in the manifest")


if __name__ == "__main__":
    main()
