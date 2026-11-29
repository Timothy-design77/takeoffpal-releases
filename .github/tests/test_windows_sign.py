#!/usr/bin/env python3
"""Windows signing self-test (from the T-370 Sol review fixtures, Nov 11-12, extended Nov 29).

Run with: uv run --with pyyaml python .github/tests/test_windows_sign.py [checkout]
Optional tools: pwsh and makensis on PATH (or T370_PWSH, T370_MAKENSIS); the CI job installs both.
All installer bytes and certificate results are fixtures. No Azure or other signing service is called and no secret is
read. Proves: no signing values -> skip cleanly; some -> fail; all -> every write step runs; the Ship gate follows
signing-policy.json even with no values set; every signature must name the policy's signer (TakeoffPal LLC).
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

REPO = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]).resolve()
sys.argv = sys.argv[:1]
SCRIPT = REPO / '.github/windows-sign-tools.py'
SIGN = yaml.safe_load((REPO / '.github/workflows/windows-sign.yml').read_text())
SHIP = yaml.safe_load((REPO / '.github/workflows/ship.yml').read_text())
REQUIRED = (
    'AZURE_CLIENT_ID', 'AZURE_TENANT_ID', 'AZURE_SUBSCRIPTION_ID',
    'AZURE_ARTIFACT_SIGNING_ACCOUNT', 'AZURE_ARTIFACT_SIGNING_PROFILE',
    'AZURE_ARTIFACT_SIGNING_ENDPOINT',
)
PWSH = os.environ.get('T370_PWSH') or shutil.which('pwsh')
MAKENSIS = os.environ.get('T370_MAKENSIS') or shutil.which('makensis')


def step(workflow, job, name):
    return next(s for s in workflow['jobs'][job]['steps'] if s.get('name') == name)


class ReviewFixtures(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='t370-review-')
        self.root = Path(self.temp.name)
        self.env = os.environ.copy()
        for key in REQUIRED:
            self.env.pop(key, None)
        self.env['GITHUB_WORKSPACE'] = str(REPO)
        self.env['RUNNER_TEMP'] = str(self.root)
        self.env['PYTHON'] = sys.executable
        self.env['GITHUB_OUTPUT'] = str(self.root / 'output')
        self.env['ProgramFiles'] = str(self.root / 'absent-program-files')
        self.env['ProgramFiles(x86)'] = str(self.root / 'absent-program-files-x86')
        self.env['T370_SUBJECT'] = 'CN=TakeoffPal LLC, O=TakeoffPal LLC, L=Fixture, S=Florida, C=US'
        self.env.pop('EXPECTED_PUBLISHER', None)

    def tearDown(self):
        self.temp.cleanup()

    def run_child(self, name, command, expected=0, **kwargs):
        result = subprocess.run(command, cwd=kwargs.pop('cwd', REPO), env=kwargs.pop('env', self.env),
                                text=True, capture_output=True, **kwargs)
        print(f'  {name}: exit {result.returncode}', flush=True)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def cli(self, *args, expected=0):
        return self.run_child(' '.join(map(str, args[:1])),
                              [sys.executable, str(SCRIPT), *map(str, args)], expected)

    def configured(self):
        self.env.update({name: 'fixture-present' for name in REQUIRED})

    def checkout_with_policy(self, windows):
        """A copy of the checkout's .github with signing-policy.json's windows rule set to `windows`."""
        copy = self.root / 'checkout'
        shutil.copytree(REPO / '.github', copy / '.github')
        policy = copy / '.github/signing-policy.json'
        data = json.loads(policy.read_text())
        data['windows'] = windows
        policy.write_text(json.dumps(data))
        return copy

    def test_ready_absent_partial_and_present(self):
        self.cli('ready', expected=2)
        self.env[REQUIRED[0]] = 'fixture-present'
        partial = self.cli('ready', expected=1)
        self.assertIn('Set all six or none', partial.stderr)
        self.assertNotIn('fixture-present', partial.stdout + partial.stderr)
        self.configured()
        self.cli('ready')

    def test_policy_and_commit_from_tag(self):
        self.assertEqual(self.cli('policy', 'signer').stdout.strip(), 'TakeoffPal LLC')
        self.assertIn(self.cli('policy', 'windows').stdout.strip(), ('required', 'optional'))
        self.cli('policy', 'linux', expected=1)
        self.assertEqual(self.cli('commit-from-tag', 'v5.2.0-9212fa1f').stdout.strip(), '9212fa1f')
        self.assertEqual(self.cli('commit-from-tag', 'v5.2.0-beta8-b8d77e98').stdout.strip(), 'b8d77e98')
        for bad in ('v5.2.0', 'v5.2.0-B8D77E98', 'v5.2.0-b8d77e9'):
            self.cli('commit-from-tag', bad, expected=1)

    def test_sha_round_trip_corruption_and_missing(self):
        setup = self.root / 'TakeoffPal-Setup.exe'
        setup.write_bytes(b'unsigned installer fixture')
        self.cli('write-sha', setup)
        expected = hashlib.sha256(setup.read_bytes()).hexdigest()
        self.assertEqual(setup.with_suffix('.exe.sha256').read_text(),
                         f'{expected}  TakeoffPal-Setup.exe\n')
        self.cli('check-sha', setup)
        setup.write_bytes(b'changed')
        self.cli('check-sha', setup, expected=1)
        setup.unlink()
        self.cli('check-sha', setup, expected=1)

    def test_find_build_zero_one_and_many(self):
        self.cli('find-build', self.root, expected=1)
        build = self.root / '$PLUGINSDIR/build'
        build.mkdir(parents=True)
        (build / 'build-manifest.json').write_text('{}')
        found = self.cli('find-build', self.root)
        self.assertEqual(found.stdout.strip(), str(build))
        (self.root / 'build-manifest.json').write_text('{}')
        self.cli('find-build', self.root, expected=1)

    def test_refresh_manifest_after_signing_and_missing_file(self):
        binary = self.root / 'inner.pyd'
        binary.write_bytes(b'fixture bytes after signing')
        manifest = {'source_commit': 'fixture-source', 'files': {
            'inner.pyd': {'sha256': 'old', 'bytes': 1, 'keep': True},
        }}
        target = self.root / 'build-manifest.json'
        target.write_text(json.dumps(manifest))
        self.cli('update-manifest', self.root)
        updated = json.loads(target.read_text())
        self.assertEqual(updated['source_commit'], 'fixture-source')
        self.assertEqual(updated['files']['inner.pyd'], {
            'sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
            'bytes': binary.stat().st_size, 'keep': True,
        })
        self.cli('update-manifest', self.root)
        binary.unlink()
        self.cli('update-manifest', self.root, expected=1)

    def test_latest_absent_matching_stale_and_missing_windows(self):
        sha = self.root / 'TakeoffPal-Setup.exe.sha256'
        sha.write_text('a' * 64 + '  TakeoffPal-Setup.exe\n')
        self.cli('check-latest', '-', sha)
        note = self.root / 'latest.json'
        note.write_text(json.dumps({'windows': {'sha256': 'A' * 64}}))
        self.cli('check-latest', note, sha)
        note.write_text(json.dumps({'windows': {'sha256': 'b' * 64}}))
        self.cli('check-latest', note, sha, expected=1)
        note.write_text('{}')
        self.cli('check-latest', note, sha, expected=1)

    def test_version_and_unknown_command(self):
        result = self.cli('version-from-tag', 'v5.2.0-beta8-01234567')
        self.assertEqual(result.stdout.strip(), '5.2.0-beta8-01234567')
        result = self.cli('version-from-tag', '5.2.0')
        self.assertEqual(result.stdout.strip(), '5.2.0')
        self.cli('version-from-tag', '', expected=1)
        self.cli('unknown-command', expected=1)

    def test_signing_ready_step_is_inert_and_all_writes_are_gated(self):
        body = step(SIGN, 'sign', 'Skip signing when Azure values are absent')['run']
        self.run_child('windows-sign ready absent', ['bash', '-e', '-c', body])
        self.assertEqual((self.root / 'output').read_text(), 'sign=false\n')
        self.configured()
        self.run_child('windows-sign ready configured', ['bash', '-e', '-c', body])
        self.assertTrue((self.root / 'output').read_text().endswith('sign=true\n'))
        steps = SIGN['jobs']['sign']['steps']
        ready_index = next(i for i, s in enumerate(steps) if s.get('id') == 'ready')
        self.assertTrue(all(s.get('if') == "steps.ready.outputs.sign == 'true'"
                            for s in steps[ready_index + 1:]))

    def test_ship_actual_bash_gate_skips_or_propagates_verifier_failure(self):
        body = step(SHIP, 'check',
                    'When signing-policy.json requires it or signing is set up, Setup.exe must be signed by the LLC')['run']
        fake_bin = self.root / 'bin'
        fake_bin.mkdir()
        marker = self.root / 'pwsh-called'
        stub = fake_bin / 'pwsh'
        stub.write_text('#!/bin/sh\nprintf called > "$T370_MARKER"\nexit 1\n')
        stub.chmod(0o755)
        self.env['PATH'] = str(fake_bin) + os.pathsep + self.env['PATH']
        self.env['T370_MARKER'] = str(marker)
        self.run_child('ship absent, policy optional', ['bash', '-e', '-c', body],
                       cwd=self.checkout_with_policy('optional'))
        self.assertFalse(marker.exists())
        shutil.rmtree(self.root / 'checkout')
        # Required by policy: Ship verifies even though no signing value is set (a deleted secret ships nothing unsigned).
        self.run_child('ship absent, policy required, verifier fails', ['bash', '-e', '-c', body], 1,
                       cwd=self.checkout_with_policy('required'))
        self.assertEqual(marker.read_text(), 'called')
        marker.unlink()
        shutil.rmtree(self.root / 'checkout')
        self.env[REQUIRED[0]] = 'fixture-present'
        self.run_child('ship partial values', ['bash', '-e', '-c', body], 1,
                       cwd=self.checkout_with_policy('optional'))
        self.assertFalse(marker.exists())
        shutil.rmtree(self.root / 'checkout')
        self.configured()
        self.run_child('ship configured, verifier fails', ['bash', '-e', '-c', body], 1)
        self.assertEqual(marker.read_text(), 'called')
        if PWSH:
            unsigned = self.root / 'in/TakeoffPal-Setup.exe'
            unsigned.parent.mkdir()
            unsigned.write_bytes(b'unsigned installer fixture')
            runner = self.root / 'gate-runner.ps1'
            runner.write_text(self.certificate_stub().replace(
                "-like 'unsigned*'", "-like '*'") + '''
$helper = $args[2]
$helperArgs = $args[3..($args.Count - 1)]
& $helper @helperArgs
exit $LASTEXITCODE
''')
            self.env['T370_REAL_PWSH'] = PWSH
            self.env['T370_GATE_RUNNER'] = str(runner)
            stub.write_text('#!/bin/sh\nexec "$T370_REAL_PWSH" -NoLogo -NoProfile '
                            '-File "$T370_GATE_RUNNER" "$@"\n')
            failed = self.run_child('ship gate and actual helper, mocked NotSigned',
                                    ['bash', '-e', '-c', body], 1)
            self.assertIn('NotSigned', failed.stdout + failed.stderr)

    @unittest.skipUnless(MAKENSIS, 'set T370_MAKENSIS to run the NSIS regressions')
    def test_nsis_script_directory_and_uninstaller_hook_exit(self):
        rebuild = step(SIGN, 'sign', 'Rebuild the installer and sign the uninstaller')['run']
        self.assertIn('& $makensis /NOCD ', rebuild)
        finalize = next(line for line in rebuild.splitlines() if '$finalize =' in line)
        self.assertTrue(finalize.endswith(' = 0"'), finalize)
        source = self.root / 'source'
        source.mkdir()
        (source / 'setup_install.ps1').write_text('fixture helper')
        (source / 'uninstall.ps1').write_text('fixture helper')
        script = self.root / 'signed.nsi'
        base = f'Name "Fixture"\nOutFile "{self.root}/Fixture.exe"\n'
        script.write_text(base + 'Section\nFile "setup_install.ps1"\nFile "uninstall.ps1"\nSectionEnd\n')
        wrong = subprocess.run([MAKENSIS, '-V2', str(script)], cwd=source,
                               env=self.env, capture_output=True, text=True)
        print(f'  NSIS temp script, no NOCD: exit {wrong.returncode}', flush=True)
        self.assertEqual(wrong.returncode, 1, wrong.stdout + wrong.stderr)
        self.assertIn('setup_install.ps1', wrong.stdout + wrong.stderr)
        fixed = subprocess.run([MAKENSIS, '-V2', '-NOCD', str(script)], cwd=source,
                               env=self.env, capture_output=True, text=True)
        print(f'  NSIS temp script, NOCD: exit {fixed.returncode}', flush=True)
        self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
        uninstaller = ('Section\nWriteUninstaller "$INSTDIR/uninstall.exe"\nSectionEnd\n'
                       'Section "Uninstall"\nSectionEnd\n')
        script.write_text(base + uninstaller + "!uninstfinalize 'exit 7'\n")
        self.run_child('NSIS failing uninstaller hook, no comparator',
                       [MAKENSIS, '-V2', str(script)])
        script.write_text(base + uninstaller + "!uninstfinalize 'exit 7' = 0\n")
        self.run_child('NSIS failing uninstaller hook, comparator',
                       [MAKENSIS, '-V2', str(script)], 1)

    def ps(self, body, label, expected=0):
        runner = self.root / 'runner.ps1'
        runner.write_text(body)
        return self.run_child(label, [PWSH, '-NoLogo', '-NoProfile', '-File', str(runner)], expected)

    def certificate_stub(self):
        return '''
function Get-AuthenticodeSignature {
    param([string]$FilePath)
    $status = if ((Split-Path $FilePath -Leaf) -like 'unsigned*') { 'NotSigned' } else { 'Valid' }
    [pscustomobject]@{
        Status = $status
        SignerCertificate = [pscustomobject]@{ Subject=$env:T370_SUBJECT; Issuer='Fixture'; Thumbprint='Fixture' }
        TimeStamperCertificate = [pscustomobject]@{ NotBefore=[datetime]'2001-02-03T04:05:06' }
    }
}
'''

    @unittest.skipUnless(PWSH, 'set T370_PWSH to run mocked PowerShell control flow')
    def test_verifier_requires_valid_signature_and_timestamp(self):
        valid = self.root / 'valid file.exe'
        valid.write_bytes(b'fixture')
        unsigned = self.root / 'unsigned.exe'
        unsigned.write_bytes(b'fixture')
        prefix = self.certificate_stub()
        no_stamp = prefix.replace(
            "[pscustomobject]@{ NotBefore=[datetime]'2001-02-03T04:05:06' }", '$null')
        helper = REPO / '.github/sign-windows.ps1'
        self.ps(prefix + f'& "{helper}" verify "{self.root}/missing.exe"\n',
                'missing verifier input', 1)
        self.ps(prefix + f'& "{helper}" verify "{unsigned}"\n',
                'mocked Authenticode NotSigned', 1)
        self.ps(no_stamp + f'& "{helper}" verify "{valid}"\n',
                'mocked Authenticode Valid, no timestamp', 1)
        printed = self.ps(prefix + f'& "{helper}" verify "{valid}"\n',
                          'mocked Authenticode Valid with timestamp, no signtool')
        self.assertNotIn('2001-02-03', printed.stdout)
        self.assertNotIn('timestamp:', printed.stdout)
        self.assertIn('subject: CN=TakeoffPal LLC', printed.stdout)
        fake_bin = self.root / 'bin'
        fake_bin.mkdir()
        tool = fake_bin / 'signtool.exe'
        tool.write_text("""#!/bin/sh
printf '%s\\n' "$@" > "$T370_TOOL_ARGS"
exit "${T370_TOOL_EXIT:-0}"
""")
        tool.chmod(0o755)
        recorded = self.root / 'signtool-args'
        self.env['T370_TOOL_ARGS'] = str(recorded)
        self.env['PATH'] = str(fake_bin) + os.pathsep + self.env['PATH']
        self.ps(no_stamp + f'& "{helper}" verify "{valid}"\n',
                'missing timestamp rejected even with successful signtool', 1)
        self.assertFalse(recorded.exists())
        self.ps(prefix + f'& "{helper}" verify "{valid}"\n',
                'mocked Authenticode Valid with timestamp, signtool succeeds')
        self.assertEqual(recorded.read_text().splitlines(),
                         ['verify', '/pa', '/tw', '/v', str(valid)])
        for code in (1, 2):
            self.env['T370_TOOL_EXIT'] = str(code)
            self.ps(prefix + f'& "{helper}" verify "{valid}"\n',
                    f'signtool exit {code} is rejected', 1)

    @unittest.skipUnless(PWSH, 'set T370_PWSH to run mocked PowerShell control flow')
    def test_verifier_requires_the_llc_as_publisher(self):
        valid = self.root / 'valid.exe'
        valid.write_bytes(b'fixture')
        helper = REPO / '.github/sign-windows.ps1'
        call = self.certificate_stub() + f'& "{helper}" verify "{valid}"\n'
        self.env['EXPECTED_PUBLISHER'] = 'TakeoffPal LLC'
        self.ps(call, 'signed by TakeoffPal LLC')
        self.env['T370_SUBJECT'] = 'CN=Some Person, O=Some Person, L=Fixture, S=Florida, C=US'
        refused = self.ps(call, 'valid personal certificate refused', 1)
        self.assertIn("not 'TakeoffPal LLC'", refused.stdout + refused.stderr)
        self.env['T370_SUBJECT'] = 'CN=TakeoffPal LLC Holdings, O=Other, C=US'
        self.ps(call, 'a longer name containing the LLC is refused', 1)
        self.env['T370_SUBJECT'] = 'CN=TAKEOFFPAL LLC, O=TAKEOFFPAL LLC, C=US'
        self.ps(call, 'a case difference is refused (policy must name it exactly)', 1)
        self.env['T370_SUBJECT'] = 'CN="TakeoffPal, LLC", O="TakeoffPal, LLC", C=US'
        self.env['EXPECTED_PUBLISHER'] = 'TakeoffPal, LLC'
        self.ps(call, 'a quoted CN with a comma matches exactly')

    @unittest.skipUnless(PWSH, 'set T370_PWSH to run mocked PowerShell control flow')
    def test_inner_loop_checks_every_signing_extension_and_rejects_empty(self):
        build = self.root / 'build'
        build.mkdir()
        nested = build / 'nested'
        nested.mkdir()
        extensions = step(SIGN, 'sign', 'Sign inner PE files')['with']['files-folder-filter'].split(',')
        for index, ext in enumerate(extensions):
            folder = build if index < 3 else nested
            (folder / f'{index}.{ext.upper()}').write_bytes(b'fixture')
        (build / 'unsigned.txt').write_bytes(b'not a signing target')
        (build / 'directory.dll').mkdir()
        self.env['BUILD'] = str(build)
        body = step(SIGN, 'sign', 'Refresh build-manifest hashes and install NSIS')['run']
        loop = body[body.index('$exts ='):body.index('choco install')]
        marker = self.root / 'verified'
        self.env['T370_VERIFIED'] = str(marker)
        prefix = self.certificate_stub().replace(
            '    $status = if',
            '    Add-Content -LiteralPath $env:T370_VERIFIED -Value $FilePath\n    $status = if')
        self.ps(prefix + '$global:LASTEXITCODE=0\n' + loop,
                'actual inner loop, every extension, nested and uppercase files')
        self.assertEqual(set(marker.read_text().splitlines()),
                         {str(p) for p in build.rglob('*') if p.is_file() and p.suffix.lower()[1:] in extensions})
        for ext in extensions:
            unsigned = nested / f'unsigned.{ext}'
            unsigned.write_bytes(b'fixture')
            self.ps(prefix + '$global:LASTEXITCODE=0\n' + loop,
                    f'actual inner loop rejects unsigned {ext} beyond first three files', 1)
            unsigned.unlink()
        shutil.rmtree(build)
        build.mkdir()
        self.ps(prefix + '$global:LASTEXITCODE=0\n' + loop,
                'actual inner loop rejects no PE files', 1)

    @unittest.skipUnless(PWSH, 'set T370_PWSH to run mocked PowerShell control flow')
    def test_uninstaller_hook_verifies_after_signing(self):
        self.configured()
        uninstaller = self.root / 'uninstaller.exe'
        uninstaller.write_bytes(b'fixture')
        marker = self.root / 'signed'
        self.env['T370_SIGNED'] = str(marker)
        helper = REPO / '.github/windows/sign-one.ps1'
        # Replace only the cloud module boundary; run the actual hook and verifier.
        prefix = self.certificate_stub() + """
function Import-Module { param($Name, $ErrorAction) }
function Invoke-ArtifactSigning {
    Set-Content -LiteralPath $env:T370_SIGNED -Value 'called'
    $global:LASTEXITCODE = 0
}
"""
        self.ps(prefix + f'& "{helper}" "{uninstaller}"\n',
                'actual uninstaller hook with mocked signing and valid timestamped signature')
        self.assertEqual(marker.read_text().strip(), 'called')
        invalid = prefix.replace("-like 'unsigned*'", "-like '*'")
        self.ps(invalid + f'& "{helper}" "{uninstaller}"\n',
                'actual uninstaller hook rejects mocked NotSigned after signing', 1)
        no_stamp = prefix.replace(
            "[pscustomobject]@{ NotBefore=[datetime]'2001-02-03T04:05:06' }", '$null')
        self.ps(no_stamp + f'& "{helper}" "{uninstaller}"\n',
                'actual uninstaller hook rejects missing timestamp after signing', 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
