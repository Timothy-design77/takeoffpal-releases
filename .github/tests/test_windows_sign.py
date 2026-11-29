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
ESIGNER = ('ES_USERNAME', 'ES_PASSWORD', 'ES_CREDENTIAL_ID', 'ES_TOTP_SECRET')
PWSH = os.environ.get('T370_PWSH') or shutil.which('pwsh')
MAKENSIS = os.environ.get('T370_MAKENSIS') or shutil.which('makensis')


def step(workflow, job, name):
    return next(s for s in workflow['jobs'][job]['steps'] if s.get('name') == name)


class ReviewFixtures(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='t370-review-')
        self.root = Path(self.temp.name)
        self.env = os.environ.copy()
        for key in REQUIRED + ESIGNER:
            self.env.pop(key, None)
            self.env.pop('HAS_' + key, None)
        for key in ('SIGN_PROVIDER', 'CODESIGNTOOL_DIR', 'CODESIGNTOOL_JAVA'):
            self.env.pop(key, None)
        self.env['GITHUB_ENV'] = str(self.root / 'github-env')
        for key in ('EXPECTED_THUMBPRINTS', 'T370_STATUS', 'T370_VERIFY_EXIT'):
            self.env.pop(key, None)
        self.env['GITHUB_WORKSPACE'] = str(REPO)
        self.env['RUNNER_TEMP'] = str(self.root)
        self.env['PYTHON'] = sys.executable
        self.env['GITHUB_OUTPUT'] = str(self.root / 'output')
        self.env['ProgramFiles'] = str(self.root / 'absent-program-files')
        self.env['ProgramFiles(x86)'] = str(self.root / 'absent-program-files-x86')
        self.env['T370_SUBJECT'] = 'CN=TakeoffPal LLC, O=TakeoffPal LLC, L=Fixture, S=Florida, C=US'
        self.env['EXPECTED_PUBLISHER'] = 'TakeoffPal LLC'  # the workflows always set it from signing-policy.json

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
        """What the workflow passes: presence flags for every value, plus the three non-secret account variables
        the uninstaller hook reads. Never a secret value."""
        self.env.update({'HAS_' + name: 'true' for name in REQUIRED})
        self.env.update({name: 'fixture-present' for name in REQUIRED if name.startswith('AZURE_ARTIFACT_SIGNING_')})

    def checkout_with_policy(self, windows, pins=None, signer=None, exceptions=None):
        """A copy of the checkout's .github with signing-policy.json's windows rule set to `windows`."""
        copy = self.root / 'checkout'
        if copy.exists():
            shutil.rmtree(copy)
        shutil.copytree(REPO / '.github', copy / '.github')
        policy = copy / '.github/signing-policy.json'
        data = json.loads(policy.read_text())
        data['windows'] = windows
        if pins is not None:
            data['windows_thumbprints'] = pins
        if signer is not None:
            data['signer'] = signer
        if exceptions is not None:
            data['unsigned_exceptions'] = exceptions
        policy.write_text(json.dumps(data))
        return copy

    def policy_cli(self, copy, *args, expected=0):
        return self.run_child('policy ' + ' '.join(args),
                              [sys.executable, str(copy / '.github/windows-sign-tools.py'), 'policy', *args], expected)

    def test_ready_absent_partial_and_present(self):
        self.cli('ready', expected=2)
        self.env['HAS_' + REQUIRED[0]] = 'true'
        partial = self.cli('ready', expected=1)
        self.assertIn('Set all 6 or none', partial.stderr)
        self.env['HAS_' + REQUIRED[0]] = 'false'
        self.cli('ready', expected=2)
        # A secret value in the environment is not a presence flag: only HAS_<NAME>=true counts.
        self.env.update({name: 'fixture-present' for name in REQUIRED})
        self.cli('ready', expected=2)
        self.configured()
        self.assertTrue(self.cli('ready').stdout.strip().endswith('provider=azure'))
        for key in REQUIRED:
            self.env.pop('HAS_' + key)
        self.env['HAS_ES_USERNAME'] = 'true'
        self.assertIn('Set all 4 or none', self.cli('ready', expected=1).stderr)
        self.env.update({'HAS_' + name: 'true' for name in ESIGNER})
        self.assertTrue(self.cli('ready').stdout.strip().endswith('provider=esigner'))
        self.configured()
        self.assertIn('Both Azure and eSigner', self.cli('ready', expected=1).stderr)

    def test_ship_binds_one_candidate(self):
        jobs = SHIP['jobs']
        self.assertEqual(jobs['check']['needs'], 'candidate')
        self.assertEqual(jobs['publish']['needs'], 'check')
        candidate = json.dumps(jobs['candidate'])
        for piece in ('release-check.py freeze', 'release-check.py preflight', 'gh run download', '$GITHUB_SHA'):
            self.assertIn(piece, candidate)
        publish = json.dumps(jobs['publish'])
        self.assertNotIn('|| true', publish)
        self.assertEqual(publish.count('release-check.py digests'), 2)
        self.assertIn('candidate.json', json.dumps(jobs['check']))
        self.assertIn('preflight_run_id', SHIP['on']['workflow_dispatch']['inputs'] if 'on' in SHIP else SHIP[True]['workflow_dispatch']['inputs'])

    def test_policy_is_validated_strictly(self):
        pin = 'A' * 40
        self.assertEqual(self.policy_cli(self.checkout_with_policy('optional'), 'thumbprints').stdout, '\n')
        self.policy_cli(self.checkout_with_policy('required'), 'windows', expected=1)  # required needs a pin
        self.assertEqual(self.policy_cli(self.checkout_with_policy('required', [pin]), 'windows').stdout, 'required\n')
        self.assertEqual(self.policy_cli(self.checkout_with_policy('required', [pin, 'B' * 40]),
                                         'thumbprints').stdout, f'{pin},{"B" * 40}\n')
        for bad in ('Required', 'required\r', 'yes', ''):
            self.policy_cli(self.checkout_with_policy(bad, [pin]), 'windows', expected=1)
        for pins in (['a' * 40], ['A' * 39], 'A' * 40):
            self.policy_cli(self.checkout_with_policy('optional', pins), 'windows', expected=1)
        copy = self.checkout_with_policy('optional')
        policy = copy / '.github/signing-policy.json'
        for mac, team, ok in (('required', '', 1), ('required', 'TEAM123456', 0), ('optional', 'team12', 1)):
            policy.write_text(json.dumps({**json.loads(policy.read_text()), 'mac': mac, 'apple_team_id': team}))
            self.policy_cli(copy, 'mac', expected=ok)
        for signer in ('', ' TakeoffPal LLC', 'TakeoffPal LLC\r'):
            self.policy_cli(self.checkout_with_policy('optional', signer=signer), 'signer', expected=1)

    def test_approved_digest_and_manifest_commit(self):
        setup = self.root / 'TakeoffPal-Setup.exe'
        setup.write_bytes(b'reviewed unsigned installer')
        self.cli('write-sha', setup)
        good = hashlib.sha256(setup.read_bytes()).hexdigest()
        self.cli('check-sha', setup, good)
        self.cli('check-sha', setup, good.upper())
        self.cli('check-sha', setup, 'f' * 64, expected=1)
        build = self.root / 'build'
        build.mkdir()
        (build / 'build-manifest.json').write_text(json.dumps({'source_commit': '9212fa1f' + '0' * 32, 'files': {}}))
        self.cli('manifest-commit', build, '9212fa1f')
        self.cli('manifest-commit', build, 'b8d77e98', expected=1)
        (build / 'build-manifest.json').write_text(json.dumps({'source_commit': '9212fa1f', 'files': {}}))
        self.cli('manifest-commit', build, '9212fa1f', expected=1)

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
        body = step(SIGN, 'sign', 'Skip signing when no signer is set up')['run']
        self.run_child('windows-sign ready absent', ['bash', '-e', '-c', body])
        self.assertEqual((self.root / 'output').read_text(), 'sign=false\n')
        self.configured()
        self.run_child('windows-sign ready configured', ['bash', '-e', '-c', body])
        self.assertTrue((self.root / 'output').read_text().endswith('sign=true\nprovider=azure\n'))
        self.assertEqual((self.root / 'github-env').read_text(), 'SIGN_PROVIDER=azure\n')
        for key in REQUIRED:
            self.env.pop('HAS_' + key)
        self.env.update({'HAS_' + name: 'true' for name in ESIGNER})
        (self.root / 'output').unlink()
        self.run_child('windows-sign ready eSigner', ['bash', '-e', '-c', body])
        self.assertEqual((self.root / 'output').read_text(), 'sign=true\nprovider=esigner\n')
        self.env['HAS_ES_TOTP_SECRET'] = 'false'
        self.run_child('windows-sign ready partial eSigner', ['bash', '-e', '-c', body], 1)
        steps = SIGN['jobs']['sign']['steps']
        ready_index = next(i for i, s in enumerate(steps) if s.get('id') == 'ready')
        gates = {"steps.ready.outputs.sign == 'true'", "steps.ready.outputs.provider == 'azure'",
                 "steps.ready.outputs.provider == 'esigner'"}
        self.assertTrue(all(s.get('if') in gates for s in steps[ready_index + 1:]),
                        [s.get('name') for s in steps[ready_index + 1:] if s.get('if') not in gates])
        azure_actions = [s['name'] for s in steps if s.get('uses', '').startswith('azure/')]
        self.assertTrue(azure_actions)
        self.assertTrue(all(step(SIGN, 'sign', n)['if'] == "steps.ready.outputs.provider == 'azure'"
                            for n in azure_actions))
        # The eSigner secrets reach only the two steps that sign (the NSIS hook and Setup.exe), and the hook step
        # gets them only when eSigner is the chosen signer.
        using = [s['name'] for s in steps if 'secrets.ES_' in json.dumps(s.get('env', {}))]
        self.assertEqual(using, ['Skip signing when no signer is set up', 'Rebuild the installer and sign the uninstaller',
                                 'Sign Setup.exe (eSigner)'])
        self.assertTrue(all("!= ''" in v for k, v in steps[ready_index]['env'].items()))
        hook_env = step(SIGN, 'sign', 'Rebuild the installer and sign the uninstaller')['env']
        self.assertTrue(all("provider == 'esigner'" in hook_env[name] for name in ESIGNER))
        # Credentials reach only the steps that use them: no job-level env holds a secret or variable value, the
        # ready step sees presence flags only, and nothing before the credentialed steps references a secret.
        job = SIGN['jobs']['sign']
        self.assertEqual(job['environment'], 'signing')
        self.assertFalse(any('secrets.' in str(v) or 'vars.' in str(v) for v in job.get('env', {}).values()))
        ready_env = steps[ready_index]['env']
        self.assertTrue(all(k.startswith('HAS_') and "!= ''" in v for k, v in ready_env.items()), ready_env)
        login = next(i for i, s in enumerate(steps) if s.get('name') == 'Azure login')
        self.assertLess(next(i for i, s in enumerate(steps) if s.get('name', '').startswith('Install CodeSignTool')), login)
        for s in steps[:login]:
            if s.get('id') == 'ready':
                continue
            self.assertNotIn('secrets.', json.dumps(s), s.get('name'))
        self.assertNotIn('secrets.', json.dumps(SIGN['jobs']['source']).replace('secrets.ESTIMATOR_DEPLOY_KEY', ''))
        self.assertNotEqual(SIGN['jobs']['source']['environment'], 'signing')
        # The candidate is checked before the approval gate, with no environment and no credential.
        self.assertNotIn('environment', SIGN['jobs']['candidate'])
        self.assertNotIn('secrets.', json.dumps(SIGN['jobs']['candidate']))
        self.assertEqual(set(SIGN['jobs']['sign']['needs']), {'candidate', 'source'})
        self.assertIn('${{ inputs.setup_sha256 }}', SIGN['run-name'])

    def ship_gate(self):
        """The Ship Windows gate's own bash, with pwsh stubbed: -Command answers the Authenticode status
        ($T370_STATUS), -File (the verifier) records EXPECTED_* and exits $T370_VERIFY_EXIT."""
        body = step(SHIP, 'check',
                    "When signing-policy.json requires it or Setup.exe carries any signature, it must be the LLC's")['run']
        fake_bin = self.root / 'bin'
        fake_bin.mkdir(exist_ok=True)
        stub = fake_bin / 'pwsh'
        stub.write_text('#!/bin/sh\n'
                        'if [ "$2" = -Command ]; then printf "%s${T370_CR:-}\\n" "$T370_STATUS"; exit 0; fi\n'
                        'printf "%s|%s" "$EXPECTED_PUBLISHER" "$EXPECTED_THUMBPRINTS" > "$T370_MARKER"\n'
                        'exit "${T370_VERIFY_EXIT:-1}"\n')
        stub.chmod(0o755)
        self.env['PATH'] = str(fake_bin) + os.pathsep + self.env['PATH']
        self.env['T370_MARKER'] = str(self.root / 'verified-with')
        return body

    def gate(self, body, label, expected, windows, pins=None, status='NotSigned', crlf=False, exceptions=None):
        marker = self.root / 'verified-with'
        marker.unlink(missing_ok=True)
        (self.root / 'in').mkdir(exist_ok=True)
        (self.root / 'in/TakeoffPal-Setup.exe').write_bytes(b'the unsigned installer Tim approved')
        self.env['TAG'] = 'v5.2.0-9212fa1f'
        (self.root / 'verified').mkdir(exist_ok=True)
        (self.root / 'verified/TakeoffPal-Setup.exe.signed').unlink(missing_ok=True)
        self.env['T370_STATUS'] = status
        self.env.pop('T370_CR', None)
        if crlf:
            # Windows: native Python and pwsh output reach Git Bash with CRLF, and $(...) keeps the CR.
            wrapper = self.root / 'python-crlf'
            wrapper.write_text(f'#!/bin/bash\nset -o pipefail\n"{sys.executable}" "$@" | sed "s/$/\\r/"\n')
            wrapper.chmod(0o755)
            self.env['PYTHON'] = str(wrapper)
            self.env['T370_CR'] = '\r'
        else:
            self.env['PYTHON'] = sys.executable
        self.run_child(label, ['bash', '-e', '-o', 'pipefail', '-c', body], expected,
                       cwd=self.checkout_with_policy(windows, pins, exceptions=exceptions))
        return marker.read_text() if marker.exists() else None

    def test_ship_gate_follows_policy_and_signature_not_secrets(self):
        body = self.ship_gate()
        pin = 'A' * 40
        approved = hashlib.sha256(b'the unsigned installer Tim approved').hexdigest()
        exact = [{'tag': 'v5.2.0-9212fa1f', 'TakeoffPal-Setup.exe': approved}]
        for crlf in (False, True):
            tag = ' (CRLF shell)' if crlf else ''
            self.assertIsNone(self.gate(body, 'optional, unsigned, exact exception: allowed' + tag, 0, 'optional',
                                        crlf=crlf, exceptions=exact))
            self.assertEqual((self.root / 'verified/TakeoffPal-Setup.exe.signed').read_text().strip(), '0')
            # Without Tim's exception for this exact tag and file, "optional" no longer lets an unsigned build out.
            self.gate(body, 'optional, unsigned, no exception: refused' + tag, 1, 'optional', crlf=crlf)
            self.gate(body, 'exception for another tag: refused' + tag, 1, 'optional', crlf=crlf,
                      exceptions=[{**exact[0], 'tag': 'v5.2.0-b8d77e98'}])
            self.gate(body, 'exception for other bytes: refused' + tag, 1, 'optional', crlf=crlf,
                      exceptions=[{**exact[0], 'TakeoffPal-Setup.exe': 'f' * 64}])
            # Required: verified (and here refused) even with an exception and no signing value anywhere.
            seen = self.gate(body, 'required, unsigned: refused' + tag, 1, 'required', [pin], crlf=crlf,
                             exceptions=exact)
            self.assertEqual(seen, f'TakeoffPal LLC|{pin}', 'expected publisher/pins reach the verifier without a CR')
            self.assertEqual(self.gate(body, 'optional, but signed: must verify' + tag, 1, 'optional',
                                       status='Valid', crlf=crlf, exceptions=exact), 'TakeoffPal LLC|')
            self.gate(body, 'bad signature: must verify' + tag, 1, 'optional', status='HashMismatch', crlf=crlf,
                      exceptions=exact)
            self.env['T370_VERIFY_EXIT'] = '0'
            self.gate(body, 'required, verifier passes' + tag, 0, 'required', [pin], status='Valid', crlf=crlf)
            self.assertEqual((self.root / 'verified/TakeoffPal-Setup.exe.signed').read_text().strip(), '1')
            self.env.pop('T370_VERIFY_EXIT')
        self.gate(body, 'required without a pin: policy refused', 1, 'required')
        self.gate(body, 'unknown policy value refused', 1, 'Required', [pin])
        self.gate(body, 'malformed exception refused', 1, 'optional', exceptions=[{'tag': 'v5.2.0-9212fa1f'}])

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
        self.env['T370_SUBJECT'] = 'CN=TakeoffPal LLC, O=TakeoffPal LLC, C=US'
        for bad in ('', 'TakeoffPal LLC\r', ' TakeoffPal LLC'):
            self.env['EXPECTED_PUBLISHER'] = bad
            self.ps(call, f'expected publisher {bad!r} refused', 1)
        self.env['EXPECTED_PUBLISHER'] = 'TakeoffPal LLC'
        self.env['EXPECTED_THUMBPRINTS'] = 'B' * 40 + ',' + 'C' * 40
        self.ps(call, 'right name, certificate not pinned: refused', 1)
        self.env['EXPECTED_THUMBPRINTS'] = 'B' * 40 + ',FIXTURE'
        self.ps(call, 'right name and a pinned certificate')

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
        body = step(SIGN, 'sign', 'Verify every inner PE file')['run']
        loop = body[body.index('$exts ='):]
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


    def fake_java(self, exit_code=0, text='Code signed successfully: fixture'):
        java = self.root / 'java'
        # A CodeSignTool stand-in that echoes the credentials it was given, whole and in fragments, as a vendor tool
        # might in an error: none of it may reach the job log.
        java.write_text(f"""#!/bin/sh
printf '%s\\n' "$@" > "$T370_JAVA_ARGS"
pwd > "$T370_JAVA_CWD"
echo "user=$ES_USERNAME pw=$ES_PASSWORD totp=$ES_TOTP_SECRET cred=$ES_CREDENTIAL_ID"
echo "pw-fragment=$(printf '%s' "$ES_PASSWORD" | cut -c3-12) totp-reversed=$(printf '%s' "$ES_TOTP_SECRET" | rev)"
echo '{text}'
exit {exit_code}
""")
        java.chmod(0o755)
        tool = self.root / 'cst'
        (tool / 'jar').mkdir(parents=True, exist_ok=True)
        self.env.update({'ES_USERNAME': 'fixture-user-42', 'ES_PASSWORD': 'fixture-password-9876543210',
                         'ES_CREDENTIAL_ID': 'fixture-credential-0001', 'ES_TOTP_SECRET': 'FIXTURETOTPSEEDABCDEFG'})
        self.env.update({'CODESIGNTOOL_DIR': str(tool), 'CODESIGNTOOL_JAVA': str(java),
                         'T370_JAVA_ARGS': str(self.root / 'java-args'), 'T370_JAVA_CWD': str(self.root / 'java-cwd')})
        return tool

    def assert_no_credentials(self, result):
        log = result.stdout + result.stderr
        for value in ('fixture-user-42', 'fixture-password-9876543210', 'xture-pass', 'fixture-credential-0001',
                      'FIXTURETOTPSEEDABCDEFG', 'GFEDCBAEESPTOTERUTXIF', 'TOTPSEED'):
            self.assertNotIn(value, log)

    @unittest.skipUnless(PWSH, 'set T370_PWSH to run mocked PowerShell control flow')
    def test_esigner_signs_in_place_then_verifies_the_llc(self):
        target = self.root / 'TakeoffPal-Setup.exe'
        target.write_bytes(b'fixture')
        helper = REPO / '.github/windows/esigner-sign.ps1'
        call = self.certificate_stub() + f'& "{helper}" "{target}"\nexit $LASTEXITCODE\n'
        tool = self.fake_java()
        out = self.ps(call, 'eSigner signs, verifier accepts TakeoffPal LLC')
        self.assert_no_credentials(out)
        self.assertIn('eSigner signed TakeoffPal-Setup.exe', out.stdout)
        args = (self.root / 'java-args').read_text().splitlines()
        self.assertEqual(args[:3], ['-jar', str(tool / 'jar/code_sign_tool-1.3.2.jar'), 'sign'])
        self.assertIn(f'-input_file_path={target}', args)
        self.assertIn('-override', args)
        self.assertEqual((self.root / 'java-cwd').read_text().strip(), str(tool))
        self.fake_java(text='Error: invalid credentials')
        self.assert_no_credentials(self.ps(call, 'CodeSignTool exit 0 with an error line: failure, output withheld', 1))
        self.fake_java(text='Done')
        self.assert_no_credentials(self.ps(call, 'CodeSignTool exit 0 without its success line: failure', 1))
        self.fake_java(exit_code=1)
        self.assert_no_credentials(self.ps(call, 'CodeSignTool exit 1: failure, output withheld', 1))
        self.fake_java()
        self.env['T370_SUBJECT'] = 'CN=Some Person, O=Some Person, C=US'
        self.ps(call, 'signed, but not by the LLC', 1)
        self.env['T370_SUBJECT'] = 'CN=TakeoffPal LLC, O=TakeoffPal LLC, C=US'
        self.env.pop('ES_TOTP_SECRET')
        self.ps(call, 'a missing eSigner value is a failure', 1)

    @unittest.skipUnless(PWSH, 'set T370_PWSH to run mocked PowerShell control flow')
    def test_uninstaller_hook_uses_esigner_when_chosen(self):
        uninstaller = self.root / 'uninstaller.exe'
        uninstaller.write_bytes(b'fixture')
        self.fake_java()
        self.env['SIGN_PROVIDER'] = 'esigner'
        helper = REPO / '.github/windows/sign-one.ps1'
        out = self.ps(self.certificate_stub() + f'& "{helper}" "{uninstaller}"\nexit $LASTEXITCODE\n',
                      'uninstaller hook hands the file to eSigner')
        self.assert_no_credentials(out)
        self.assertIn(f'-input_file_path={uninstaller}', (self.root / 'java-args').read_text().splitlines())


if __name__ == '__main__':
    unittest.main(verbosity=2)
