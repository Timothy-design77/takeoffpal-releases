"""Runs on windows-latest only (windows-sign-selftest.yml): Ship's actual Windows gate under Git Bash with the real
Python and PowerShell, where native output reaches $(...) with CRLF. No secret is read; nothing is uploaded.

  python -I .github/tests/windows_shell_gate.py

Cases: the helper's output has no CR; the workflows' commit captures give exactly the commit; with no signing value at
all, unsigned + optional passes and unsigned + required fails; a real timestamped Microsoft signature fails as
TakeoffPal LLC, passes when the policy names Microsoft, and passes or fails on the certificate pin. Exit 0 = all pass.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
BASH = r'C:\Program Files\Git\bin\bash.exe'  # Git Bash, which `shell: bash` uses on GitHub's Windows runners
GATE = "When signing-policy.json requires it or Setup.exe carries any signature, it must be the LLC's"
body = next(s for s in yaml.safe_load((REPO / '.github/workflows/ship.yml').read_text())['jobs']['check']['steps']
            if s.get('name') == GATE)['run']
fails = 0


def check(name, ok):
    global fails
    print(('ok   ' if ok else 'FAIL ') + name, flush=True)
    fails += 0 if ok else 1


def run(*command, cwd=REPO, env=None):
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True)


helper = str(REPO / '.github/windows-sign-tools.py')
raw = run(sys.executable, '-I', helper, 'policy', 'windows').stdout
check(f'helper output ends in LF only ({raw!r})', raw.endswith(b'\n') and b'\r' not in raw)
capture = run(BASH, '-c', f'c="$("{sys.executable}" -I "{helper}" commit-from-tag v5.2.0-9212fa1f)"; '
                          '[ "$c" = 9212fa1f ]')
check('Git Bash $(...) of commit-from-tag is exactly the commit', capture.returncode == 0)
pwsh = run('pwsh', '-NoProfile', '-Command',
           f'$c = (python "{helper}" commit-from-tag v5.2.0-9212fa1f | Out-String).Trim(); '
           'if ($c -cne "9212fa1f") { exit 1 }')
check('PowerShell capture of commit-from-tag (as in windows-sign) is exactly the commit', pwsh.returncode == 0)

roots = [Path(os.environ.get('ProgramFiles(x86)', '')), Path(os.environ.get('ProgramFiles', ''))]
signed = next(p for root in roots if (root / 'Windows Kits/10/bin').is_dir()
              for p in sorted((root / 'Windows Kits/10/bin').rglob('signtool.exe'), reverse=True)
              if p.parent.name == 'x64')
thumb = run('pwsh', '-NoProfile', '-Command',
            f"(Get-AuthenticodeSignature -LiteralPath '{signed}').SignerCertificate.Thumbprint").stdout.decode().strip()


def unsigned_copy(source: Path, target: Path) -> None:
    """A real PE with its Authenticode signature removed (security directory zeroed, certificate table cut off),
    like the unsigned Setup.exe NSIS writes."""
    data = bytearray(source.read_bytes())
    pe = int.from_bytes(data[0x3C:0x40], 'little')
    magic = int.from_bytes(data[pe + 24:pe + 26], 'little')
    entry = pe + 24 + (96 if magic == 0x10B else 112) + 8 * 4
    offset = int.from_bytes(data[entry:entry + 4], 'little')
    data[entry:entry + 8] = bytes(8)
    target.write_bytes(bytes(data[:offset] if offset else data))


def gate(label, expect_pass, windows, installer, pins=(), signer='TakeoffPal LLC', exception=False):
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        shutil.copytree(REPO / '.github', tmp / 'checkout/.github')
        policy = tmp / 'checkout/.github/signing-policy.json'
        data = json.loads(policy.read_text())
        (tmp / 'in').mkdir()
        if installer is None:
            unsigned_copy(signed, tmp / 'in/TakeoffPal-Setup.exe')
        else:
            shutil.copyfile(installer, tmp / 'in/TakeoffPal-Setup.exe')
        approved = hashlib.sha256((tmp / 'in/TakeoffPal-Setup.exe').read_bytes()).hexdigest()
        exceptions = [{'tag': 'v5.2.0-9212fa1f', 'TakeoffPal-Setup.exe': approved}] if exception else []
        data.update(windows=windows, windows_thumbprints=list(pins), signer=signer, unsigned_exceptions=exceptions)
        policy.write_text(json.dumps(data))
        env = {**os.environ, 'PYTHON': sys.executable, 'RUNNER_TEMP': str(tmp), 'TAG': 'v5.2.0-9212fa1f'}
        for name in [n for n in env if n.startswith(('AZURE_', 'HAS_', 'ES_', 'EXPECTED_'))]:
            env.pop(name)
        result = run(BASH, '-e', '-o', 'pipefail', '-c', body, cwd=tmp / 'checkout', env=env)
        check(f'{label}: exit {result.returncode}', (result.returncode == 0) == expect_pass)


with tempfile.TemporaryDirectory() as probe:
    stripped = Path(probe) / 'unsigned.exe'
    unsigned_copy(signed, stripped)
    status = run('pwsh', '-NoProfile', '-Command',
                 f"(Get-AuthenticodeSignature -LiteralPath '{stripped}').Status").stdout.decode().strip()
    check(f'the stripped copy reads as NotSigned ({status})', status == 'NotSigned')
gate('no values, unsigned, optional, Tim\'s exact exception: allowed', True, 'optional', None, exception=True)
gate('no values, unsigned, optional, no exception: refused', False, 'optional', None)
gate('no values, unsigned, required: refused', False, 'required', None, ['A' * 40])
gate('Microsoft-signed file as TakeoffPal LLC: refused', False, 'optional', signed)
gate('Microsoft-signed file, policy names Microsoft: allowed', True, 'optional', signed,
     signer='Microsoft Corporation')
gate('required with the real certificate pinned: allowed', True, 'required', signed, [thumb],
     signer='Microsoft Corporation')
gate('required with another certificate pinned: refused', False, 'required', signed, ['A' * 40],
     signer='Microsoft Corporation')
sys.exit(1 if fails else 0)
