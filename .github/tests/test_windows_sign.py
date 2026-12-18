"""Windows signing self-test: windows-sign.yml, .github/windows/*.ps1 and Ship's Windows gate, with no secret and no
release touched.

  uv run --no-project --with pyyaml==6.0.2 python -I .github/tests/test_windows_sign.py

Fixtures (Linux, pwsh and makensis on PATH; Authenticode, CodeSignTool and Invoke-ArtifactSigning stubbed): the sign
job skips unless WINDOWS_SIGNING_PROVIDER is artifact-signing or esigner and that provider's values are all set; some
but not all fails; none skips and the unsigned Setup.exe stays. Ship's gate follows signing-policy.json and the file,
never which secrets exist. A signed file must be timestamped and its CN must be exactly one of signers. CodeSignTool's
output and Artifact Signing's output, which may echo credentials, never reach the log.
Real (Windows runner, REAL_WINDOWS=1): real Authenticode signatures. Self-signed certificates trusted on that throwaway
runner only sign a small exe; the gate accepts only a timestamped signature whose CN is one of the policy's signers.
"""
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
SIGN = yaml.safe_load((REPO / '.github/workflows/windows-sign.yml').read_text())
SHIP = yaml.safe_load((REPO / '.github/workflows/ship.yml').read_text())
BUILD = (REPO / '.github/workflows/build.yml').read_text()
GATE = next(s for s in SHIP['jobs']['check']['steps'] if s.get('name', '').startswith('Windows gate'))
READY = next(s for s in SIGN['jobs']['sign']['steps'] if s.get('id') == 'ready')
PWSH = shutil.which('pwsh')
MAKENSIS = shutil.which('makensis')
SECRETS = ('ES_USERNAME', 'ES_PASSWORD', 'ES_CREDENTIAL_ID', 'ES_TOTP_SECRET')
REAL = os.name == 'nt' and os.environ.get('REAL_WINDOWS') == '1'

# Replaces only Get-AuthenticodeSignature; check-signature.ps1 and the gate run as written.
STUB = '''
function Get-AuthenticodeSignature {
    param([string]$LiteralPath)
    $status = $env:FAKE_STATUS
    $stamp = if ($env:FAKE_STAMPED -eq '1') { [pscustomobject]@{ Subject = 'CN=Timestamper' } } else { $null }
    [pscustomobject]@{ Status = $status; TimeStamperCertificate = $stamp
        SignerCertificate = [pscustomobject]@{ Subject = $env:FAKE_SUBJECT; Issuer = 'CN=Fixture CA'
            SubjectName = [Security.Cryptography.X509Certificates.X500DistinguishedName]::new($env:FAKE_SUBJECT) } }
}
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='t335-')
        self.root = Path(self.temp.name)
        self.env = {k: v for k, v in os.environ.items() if k not in SECRETS and not k.startswith('FAKE_')}
        self.env['RUNNER_TEMP'] = str(self.root)
        (self.root / 'in').mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def run_child(self, label, command, expected, **kwargs):
        result = subprocess.run(command, env=self.env, text=True, capture_output=True, **kwargs)
        print(f'  {label}: exit {result.returncode}', flush=True)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def checkout(self, windows='optional', signer='TakeoffPal LLC', signers=None, drop_signers=False):
        """A copy of the checkout's .github. Windows trusts `signers` (default: just `signer`), never signer alone."""
        copy = self.root / 'checkout'
        shutil.rmtree(copy, ignore_errors=True)
        shutil.copytree(REPO / '.github', copy / '.github')
        policy = copy / '.github/signing-policy.json'
        data = {**json.loads(policy.read_text()), 'windows': windows, 'signer': signer}
        if drop_signers:
            data.pop('signers', None)
        else:
            data['signers'] = [signer] if signers is None else list(signers)
        policy.write_text(json.dumps(data))
        return copy

    def gate(self, label, expected, windows, setup, prefix='', signer='TakeoffPal LLC', signers=None):
        """Ship's actual Windows gate step on `setup`, as the check job runs it (cwd = the checkout)."""
        shutil.copyfile(setup, self.root / 'in/TakeoffPal-Setup.exe')
        script = self.root / 'gate.ps1'
        script.write_text(prefix + GATE['run'])
        return self.run_child(label, [PWSH, '-NoProfile', '-File', str(script)], expected,
                               cwd=self.checkout(windows, signer=signer, signers=signers))


@unittest.skipUnless(PWSH and os.name != 'nt', 'fixtures need pwsh on Linux')
class Fixtures(Base):
    def setUp(self):
        super().setUp()
        self.env.update(FAKE_STATUS='Valid', FAKE_STAMPED='1',
                        FAKE_SUBJECT='CN=TakeoffPal LLC, O=TakeoffPal LLC, L=Fixture, S=Florida, C=US')
        self.signed = self.root / 'signed.exe'
        self.signed.write_bytes(b'fixture')
        self.unsigned = self.root / 'unsigned.exe'
        self.unsigned.write_bytes(b'fixture')

    def test_sign_job_skips_without_values_and_fails_on_some(self):
        script = self.root / 'ready.sh'
        script.write_text(READY['run'])
        output = self.root / 'output'
        self.env['GITHUB_OUTPUT'] = str(output)
        es = ('ES_USERNAME', 'ES_PASSWORD', 'ES_CREDENTIAL_ID', 'ES_TOTP_SECRET')
        azure = (('secrets', 'AZURE_CLIENT_ID'), ('secrets', 'AZURE_TENANT_ID'), ('secrets', 'AZURE_SUBSCRIPTION_ID'),
                 ('vars', 'AZURE_ARTIFACT_SIGNING_ENDPOINT'), ('vars', 'AZURE_ARTIFACT_SIGNING_ACCOUNT'),
                 ('vars', 'AZURE_ARTIFACT_SIGNING_CERTIFICATE_PROFILE'))
        self.assertEqual(tuple(es), SECRETS)
        self.assertEqual(READY['env']['PROVIDER'], '${{ vars.WINDOWS_SIGNING_PROVIDER }}')
        self.assertEqual(READY['env']['HAS_ES'], ' '.join(f"${{{{ secrets.{n} != '' }}}}" for n in es))
        self.assertEqual(READY['env']['HAS_AZURE'], ' '.join(f"${{{{ {kind}.{n} != '' }}}}" for kind, n in azure))
        none_es = 'false false false false'
        all_es = 'true true true true'
        none_az = 'false false false false false false'
        all_az = 'true true true true true true'
        cases = (
            ('', none_es, none_az, 0, 'sign=false'),
            ('artifact-signing', all_es, none_az, 0, 'sign=false'),
            ('artifact-signing', none_es, all_az, 0, 'sign=true\nprovider=artifact-signing'),
            ('artifact-signing', none_es, 'true false false false false false', 1, None),
            ('artifact-signing', none_es, 'true true true true true false', 1, None),
            ('esigner', none_es, all_az, 0, 'sign=false'),
            ('esigner', all_es, none_az, 0, 'sign=true\nprovider=esigner'),
            ('esigner', 'true false false false', none_az, 1, None),
            ('esigner', 'true true true false', none_az, 1, None),
            ('esigner', 'false false false true', none_az, 1, None),
            ('both', all_es, all_az, 1, None),
        )
        for provider, has_es, has_azure, expected, sign in cases:
            output.write_text('')
            self.env.update(PROVIDER=provider, HAS_ES=has_es, HAS_AZURE=has_azure)
            result = self.run_child(f'provider={provider!r} azure={has_azure} es={has_es}',
                                    ['bash', '-e', str(script)], expected)
            self.assertEqual(output.read_text().strip() or None, sign)
            if provider == '' and expected == 0:
                self.assertIn('WINDOWS_SIGNING_PROVIDER is not set', result.stdout)
                self.assertIn('unsigned Setup.exe stays', result.stdout)
            if provider == 'artifact-signing' and has_azure == none_az and expected == 0:
                self.assertIn('not configured yet', result.stdout)
                self.assertIn('AZURE_ARTIFACT_SIGNING_CERTIFICATE_PROFILE', result.stdout)
                self.assertIn('unsigned Setup.exe stays', result.stdout)

    def test_only_the_signing_step_sees_secrets_and_the_token_never_meets_estimator_code(self):
        sign = SIGN['jobs']['sign']
        self.assertEqual(sign['environment'], 'signing')
        self.assertNotIn('GH_TOKEN', sign.get('env', {}))
        self.assertNotIn('environment: signing', BUILD)
        self.assertNotIn('windows-sign', BUILD)
        steps = [s for job in SIGN['jobs'].values() for s in job['steps']]
        # A secret's value (not its presence flag) reaches exactly one step, the one that signs.
        holders = [s for s in steps if re.search(r'secrets\.ES_\w+\s*}}', json.dumps(s.get('env', {})))]
        self.assertEqual([s['name'] for s in holders], [
            "Wrap the build again with Estimator's NSIS, signing the uninstaller as NSIS writes it, then sign Setup.exe"])
        self.assertEqual(sorted(k for k in holders[0]['env']), sorted(SECRETS))
        self.assertEqual(holders[0]['if'],
                         "steps.ready.outputs.sign == 'true' && steps.ready.outputs.provider == 'esigner'")
        self.assertIn("' = 0\"", holders[0]['run'])  # a failing uninstaller hook stops makensis
        # Artifact Signing uses OIDC. The three IDs are inputs of azure/login only; there is no client secret.
        raw = (REPO / '.github/workflows/windows-sign.yml').read_text()
        self.assertNotIn('AZURE_CLIENT_SECRET', raw)
        self.assertNotIn('azure-client-secret', raw)
        self.assertNotIn('azure-password', raw)
        azure_holders = [s for s in steps if re.search(r'secrets\.AZURE_\w+\s*}}', json.dumps(s))]
        self.assertEqual([s.get('name') for s in azure_holders], ['Azure login (OIDC federated credential)'])
        login = azure_holders[0]
        self.assertEqual(login['uses'], 'azure/login@a641126d1b8aa4d1fa005f4f92df94a3a4c4c906')
        self.assertEqual(login['if'],
                         "steps.ready.outputs.sign == 'true' && steps.ready.outputs.provider == 'artifact-signing'")
        self.assertEqual(sign['permissions']['id-token'], 'write')
        self.assertNotIn('id-token', SIGN['jobs']['source']['permissions'])
        action = next(s for s in steps if str(s.get('uses', '')).startswith('azure/artifact-signing-action@'))
        self.assertEqual(action['uses'], 'azure/artifact-signing-action@c7ab2a863ab5f9a846ddb8265964877ef296ee82')
        self.assertEqual(action['if'], login['if'])
        signed = action['with']
        self.assertEqual(signed['endpoint'], '${{ vars.AZURE_ARTIFACT_SIGNING_ENDPOINT }}')
        self.assertEqual(signed['signing-account-name'], '${{ vars.AZURE_ARTIFACT_SIGNING_ACCOUNT }}')
        self.assertEqual(signed['certificate-profile-name'], '${{ vars.AZURE_ARTIFACT_SIGNING_CERTIFICATE_PROFILE }}')
        self.assertEqual(signed['files'], '${{ runner.temp }}\\out\\TakeoffPal-Setup.exe')
        self.assertEqual(signed['file-digest'], 'SHA256')
        self.assertEqual(signed['timestamp-rfc3161'], 'http://timestamp.acs.microsoft.com')
        self.assertEqual(signed['timestamp-digest'], 'SHA256')
        self.assertIs(signed['cache-dependencies'], False)
        self.assertIs(signed['exclude-azure-cli-credential'], False)
        for key in ('exclude-environment-credential', 'exclude-workload-identity-credential',
                    'exclude-managed-identity-credential', 'exclude-shared-token-cache-credential',
                    'exclude-visual-studio-credential', 'exclude-visual-studio-code-credential',
                    'exclude-azure-powershell-credential', 'exclude-azure-developer-cli-credential',
                    'exclude-interactive-browser-credential'):
            self.assertIs(signed[key], True, key)
        self.assertNotIn('azure-client-id', signed)
        hook = next(s for s in steps if s.get('name', '').startswith('Wrap the build again') and 'Artifact Signing' in s['name'])
        self.assertEqual(sorted(hook['env']), [
            'AZURE_ARTIFACT_SIGNING_ACCOUNT', 'AZURE_ARTIFACT_SIGNING_CERTIFICATE_PROFILE',
            'AZURE_ARTIFACT_SIGNING_ENDPOINT'])
        self.assertNotIn('secrets.', json.dumps(hook['env']))
        self.assertIn('artifact-sign.ps1', hook['run'])
        self.assertIn("' = 0\"", hook['run'])
        self.assertIn('Install-Module -Name ArtifactSigning -RequiredVersion 0.1.8', raw)
        self.assertIn('Import-Module ArtifactSigning -RequiredVersion 0.1.8',
                      (REPO / '.github/windows/artifact-sign.ps1').read_text())
        # The token only where nothing from Estimator or the draft runs: reading the draft, unpacking it, uploading.
        self.assertEqual([s['name'] for s in steps if 'GH_TOKEN' in s.get('env', {})], [
            'The draft holds the approved Setup.exe', 'Download the approved Setup.exe and unpack its build',
            'Replace Setup.exe and its .sha256 on the draft, if it still holds the approved one'])

    def test_ship_gate_follows_policy_and_file(self):
        stub = STUB
        self.env['FAKE_STATUS'] = 'NotSigned'
        self.gate('optional, unsigned: allowed', 0, 'optional', self.unsigned, stub)
        self.gate('required, unsigned: refused', 1, 'required', self.unsigned, stub)
        self.env['FAKE_STATUS'] = 'Valid'
        self.gate('optional, signed by the LLC: checked and allowed', 0, 'optional', self.signed, stub)
        self.gate('required, signed by the LLC: allowed', 0, 'required', self.signed, stub)
        self.gate('policy value not exactly required/optional: refused', 1, 'Required', self.signed, stub)
        self.env['FAKE_SUBJECT'] = 'CN=Some Person, O=Some Person, C=US'
        self.gate('optional, signed by someone else: refused', 1, 'optional', self.signed, stub)
        self.env['FAKE_SUBJECT'] = 'CN=TakeoffPal LLC Holdings, O=TakeoffPal LLC'
        self.gate('CN only starts with the name: refused', 1, 'optional', self.signed, stub)
        self.env['FAKE_SUBJECT'] = 'O="Example Company, CN=TakeoffPal LLC, Division", CN=Example Company'
        self.gate('the name quoted inside another attribute: refused', 1, 'optional', self.signed, stub)
        self.env['FAKE_SUBJECT'] = 'O=TakeoffPal LLC, C=US'
        self.gate('no CN at all: refused', 1, 'optional', self.signed, stub)
        self.env['FAKE_SUBJECT'] = 'CN=TakeoffPal LLC, O=TakeoffPal LLC'
        self.env['FAKE_STAMPED'] = '0'
        self.gate('no timestamp: refused', 1, 'optional', self.signed, stub)
        self.env['FAKE_STAMPED'] = '1'
        for status in ('HashMismatch', 'UnknownError', 'NotTrusted'):
            self.env['FAKE_STATUS'] = status
            self.gate(f'{status}: refused', 1, 'optional', self.signed, stub)

    def check(self, label, expected, cwd):
        script = self.root / 'check.ps1'
        script.write_text(STUB + f'& "{cwd}/.github/windows/check-signature.ps1" "{self.signed}"\nexit $LASTEXITCODE\n')
        return self.run_child(label, [PWSH, '-NoProfile', '-File', str(script)], expected)

    def test_either_named_signer_passes_and_anyone_else_fails(self):
        both = ['Timothy Dunkin JR', 'TakeoffPal LLC']
        stub = STUB
        self.env.update(FAKE_STATUS='Valid', FAKE_STAMPED='1')
        for subject in ('CN=Timothy Dunkin JR, O=Timothy Dunkin JR, C=US',
                        'CN=TakeoffPal LLC, O=TakeoffPal LLC, C=US'):
            self.env['FAKE_SUBJECT'] = subject
            self.gate(f'either signer, {subject}: allowed', 0, 'optional', self.signed, stub, signers=both)
            self.gate(f'required, either signer, {subject}: allowed', 0, 'required', self.signed, stub, signers=both)
        self.env['FAKE_SUBJECT'] = 'CN=Some Person, O=Some Person, C=US'
        self.gate('either signer, someone else: refused', 1, 'optional', self.signed, stub, signers=both)
        self.env['FAKE_SUBJECT'] = 'CN=Timothy Dunkin, C=US'
        self.gate('prefix of Timothy Dunkin JR: refused', 1, 'optional', self.signed, stub, signers=both)
        self.env['FAKE_SUBJECT'] = 'CN=Timothy Dunkin JR Holdings, C=US'
        self.gate('name only starts with Timothy Dunkin JR: refused', 1, 'optional', self.signed, stub, signers=both)
        self.env['FAKE_SUBJECT'] = 'CN=Timothy Dunkin JR, O=Timothy Dunkin JR, C=US'
        self.env['FAKE_STAMPED'] = '0'
        self.gate('Timothy Dunkin JR without a timestamp: refused', 1, 'optional', self.signed, stub, signers=both)
        self.env['FAKE_STAMPED'] = '1'
        self.env['FAKE_STATUS'] = 'NotSigned'
        self.gate('required, both names listed, unsigned: refused', 1, 'required', self.unsigned, stub, signers=both)
        self.gate('optional, both names listed, unsigned: allowed', 0, 'optional', self.unsigned, stub, signers=both)
        # signer (the Mac name) is not added to the Windows allow-list.
        self.env.update(FAKE_STATUS='Valid', FAKE_SUBJECT='CN=TakeoffPal LLC, O=TakeoffPal LLC, C=US')
        self.gate('Mac signer is not an implicit Windows signer: refused', 1, 'optional', self.signed, stub,
                  signer='TakeoffPal LLC', signers=['Timothy Dunkin JR'])
        self.env['FAKE_SUBJECT'] = 'CN=Timothy Dunkin JR, C=US'
        self.gate('the one listed Windows signer: allowed', 0, 'optional', self.signed, stub,
                  signer='TakeoffPal LLC', signers=['Timothy Dunkin JR'])
        # One-element array must stay one name (ConvertFrom-Json would unwrap it).
        self.env['FAKE_SUBJECT'] = 'CN=TakeoffPal LLC, C=US'
        self.check('one allowed name, that name: allowed', 0, self.checkout(signers=['TakeoffPal LLC']))
        self.env['FAKE_SUBJECT'] = 'CN=Timothy Dunkin JR, C=US'
        self.check('one allowed name, the other real signer: refused', 1, self.checkout(signers=['TakeoffPal LLC']))
        # No signers key: the single signer string is the whole allow-list.
        self.env['FAKE_SUBJECT'] = 'CN=Timothy Dunkin JR, C=US'
        self.check('fallback to signer: that name allowed', 0,
                   self.checkout(signer='Timothy Dunkin JR', drop_signers=True))
        self.env['FAKE_SUBJECT'] = 'CN=TakeoffPal LLC, C=US'
        self.check('fallback to signer: the other name refused', 1,
                   self.checkout(signer='Timothy Dunkin JR', drop_signers=True))
        # The file Ship and the sign job actually read.
        policy = json.loads((REPO / '.github/signing-policy.json').read_text())
        self.assertEqual(policy['windows'], 'optional')
        self.assertEqual(policy['mac'], 'optional')
        self.assertEqual(policy['signer'], 'TakeoffPal LLC')
        self.assertEqual(policy['signers'], ['Timothy Dunkin JR', 'TakeoffPal LLC'])
        for subject, expected in (
                ('CN=Timothy Dunkin JR, O=Timothy Dunkin JR, C=US', 0),
                ('CN=TakeoffPal LLC, O=TakeoffPal LLC, C=US', 0),
                ('CN=Some Person, C=US', 1),
                ('CN=Timothy Dunkin, C=US', 1)):
            self.env.update(FAKE_STATUS='Valid', FAKE_STAMPED='1', FAKE_SUBJECT=subject)
            self.check(f'committed policy {subject}', expected, REPO)
        self.env['FAKE_STATUS'] = 'NotSigned'
        self.check('committed policy, unsigned: refused', 1, REPO)
        self.env.update(FAKE_STATUS='Valid', FAKE_STAMPED='0', FAKE_SUBJECT='CN=Timothy Dunkin JR, C=US')
        self.check('committed policy, no timestamp: refused', 1, REPO)
        for bad in ({'signers': 'Timothy Dunkin JR'}, {'signers': []}, {'signers': [' Timothy Dunkin JR']},
                    {'signers': ['Timothy Dunkin JR', '']}, {'signers': ['Timothy Dunkin JR', 1]}):
            copy = self.checkout()
            data = json.loads((copy / '.github/signing-policy.json').read_text())
            data.update(bad)
            (copy / '.github/signing-policy.json').write_text(json.dumps(data))
            self.env.update(FAKE_STATUS='Valid', FAKE_STAMPED='1', FAKE_SUBJECT='CN=Timothy Dunkin JR, C=US')
            self.check(f'unusable signers {bad}: refused', 1, copy)

    def fake_java(self, text='Code signed successfully: fixture', code=0):
        """A CodeSignTool stand-in that echoes the credentials, whole and in fragments, as a vendor error might."""
        java = self.root / 'java'
        java.write_text(f'''#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_JAVA_ARGS"; pwd > "$FAKE_JAVA_CWD"
echo "user=$ES_USERNAME pw=$ES_PASSWORD totp=$ES_TOTP_SECRET cred=$ES_CREDENTIAL_ID" >&2
echo "pw-part=$(printf '%s' "$ES_PASSWORD" | cut -c3-12) totp-reversed=$(printf '%s' "$ES_TOTP_SECRET" | rev)"
for a; do case "$a" in -input_file_path=*) f="${{a#-input_file_path=}}" ;; esac; done
case "$f" in *.exe) printf ' +signature' >> "$f" ;; *) echo 'Error: unsupported file type'; exit 0 ;; esac  # as 1.3.2 does
echo '{text}'
exit {code}
''')
        java.chmod(0o755)
        tool = self.root / 'cst'
        (tool / 'jar').mkdir(parents=True, exist_ok=True)
        self.env.update(ES_USERNAME='fixture-user-42', ES_PASSWORD='fixture-password-9876543210',
                        ES_CREDENTIAL_ID='fixture-credential-0001', ES_TOTP_SECRET='FIXTURETOTPSEEDABCDEFG',
                        CODESIGNTOOL_DIR=str(tool), CODESIGNTOOL_JAVA=str(java),
                        FAKE_JAVA_ARGS=str(self.root / 'java-args'), FAKE_JAVA_CWD=str(self.root / 'java-cwd'))
        return tool

    def esigner(self, label, expected, target=None):
        script = self.root / 'esigner.ps1'
        script.write_text(STUB + f'& "{REPO}/.github/windows/esigner-sign.ps1" "{target or self.signed}"\nexit $LASTEXITCODE\n')
        result = self.run_child(label, [PWSH, '-NoProfile', '-File', str(script)], expected)
        log = result.stdout + result.stderr
        for value in ('fixture-user-42', 'fixture-password-9876543210', 'xture-pass', 'fixture-credential-0001',
                      'FIXTURETOTPSEEDABCDEFG', 'GFEDCBAEESPTOTERUTXIF', 'TOTPSEED'):
            self.assertNotIn(value, log)
        return log

    def test_esigner_signs_in_place_checks_the_llc_and_never_logs_its_output(self):
        tool = self.fake_java()
        self.assertIn('eSigner signed signed.exe', self.esigner('eSigner signs, the LLC signature checks out', 0))
        args = (self.root / 'java-args').read_text().splitlines()
        self.assertEqual(args[:3], ['-jar', str(tool / 'jar/code_sign_tool-1.3.2.jar'), 'sign'])
        self.assertIn(f'-input_file_path={self.signed}', args)
        self.assertIn('-override', args)
        self.assertEqual((self.root / 'java-cwd').read_text().strip(), str(tool))
        self.assertEqual(self.signed.read_bytes(), b'fixture +signature')
        # NSIS hands the uninstaller hook an nst*.tmp: CodeSignTool gets a .exe copy, the signed bytes go back.
        uninstaller = self.root / 'nst1A2B.tmp'
        uninstaller.write_bytes(b'uninstaller')
        self.esigner('the uninstaller hook\'s .tmp file is signed through a .exe copy', 0, uninstaller)
        signed_path = next(a for a in (self.root / 'java-args').read_text().splitlines() if a.startswith('-input_file_path='))
        self.assertTrue(signed_path.endswith('.exe'), signed_path)
        self.assertEqual(uninstaller.read_bytes(), b'uninstaller +signature')
        self.fake_java(code=1)
        self.esigner('exit 1: failure, output withheld', 1)
        self.fake_java()
        self.env['FAKE_SUBJECT'] = 'CN=Some Person, O=Some Person, C=US'
        self.esigner('signed, but not by the LLC: failure', 1)
        self.env['FAKE_SUBJECT'] = 'CN=TakeoffPal LLC, O=TakeoffPal LLC, C=US'
        self.env.pop('ES_TOTP_SECRET')
        self.esigner('a missing eSigner value: failure', 1)

    def artifact(self, label, expected, target=None):
        script = self.root / 'artifact.ps1'
        script.write_text(
            'function Invoke-ArtifactSigning {\n'
            '  param($Endpoint, $CodeSigningAccountName, $CertificateProfileName, $Files,\n'
            '    $FileDigest, $TimestampRfc3161, $TimestampDigest,\n'
            '    $ExcludeEnvironmentCredential, $ExcludeWorkloadIdentityCredential,\n'
            '    $ExcludeManagedIdentityCredential, $ExcludeSharedTokenCacheCredential,\n'
            '    $ExcludeVisualStudioCredential, $ExcludeVisualStudioCodeCredential,\n'
            '    $ExcludeAzureCliCredential, $ExcludeAzurePowerShellCredential,\n'
            '    $ExcludeAzureDeveloperCliCredential, $ExcludeInteractiveBrowserCredential)\n'
            "  if ($env:FAKE_SIGN_FAIL -eq '1') { Write-Output 'fixture-azure-token-VALUE'; throw 'sign failed' }\n"
            "  Write-Output 'fixture-azure-token-VALUE'\n"
            '  [ordered]@{ Endpoint = $Endpoint; Account = $CodeSigningAccountName; Profile = $CertificateProfileName\n'
            '    Files = $Files; FileDigest = $FileDigest; TimestampRfc3161 = $TimestampRfc3161\n'
            '    TimestampDigest = $TimestampDigest\n'
            '    ExcludeEnvironmentCredential = [bool]$ExcludeEnvironmentCredential\n'
            '    ExcludeWorkloadIdentityCredential = [bool]$ExcludeWorkloadIdentityCredential\n'
            '    ExcludeManagedIdentityCredential = [bool]$ExcludeManagedIdentityCredential\n'
            '    ExcludeSharedTokenCacheCredential = [bool]$ExcludeSharedTokenCacheCredential\n'
            '    ExcludeVisualStudioCredential = [bool]$ExcludeVisualStudioCredential\n'
            '    ExcludeVisualStudioCodeCredential = [bool]$ExcludeVisualStudioCodeCredential\n'
            '    ExcludeAzureCliCredential = [bool]$ExcludeAzureCliCredential\n'
            '    ExcludeAzurePowerShellCredential = [bool]$ExcludeAzurePowerShellCredential\n'
            '    ExcludeAzureDeveloperCliCredential = [bool]$ExcludeAzureDeveloperCliCredential\n'
            '    ExcludeInteractiveBrowserCredential = [bool]$ExcludeInteractiveBrowserCredential\n'
            "  } | ConvertTo-Json | Set-Content -LiteralPath $env:FAKE_SIGN_ARGS\n"
            "  if ($Files -notlike '*.exe') { throw 'unsupported extension' }\n"
            "  [IO.File]::AppendAllText($Files, ' +signature')\n"
            '}\n' + STUB +
            f'& "{REPO}/.github/windows/artifact-sign.ps1" "{target or self.signed}"\nexit $LASTEXITCODE\n')
        result = self.run_child(label, [PWSH, '-NoProfile', '-File', str(script)], expected)
        log = result.stdout + result.stderr
        self.assertNotIn('fixture-azure-token-VALUE', log)
        self.assertNotIn('https://fixture.example/signing', log)
        return log

    def test_artifact_signing_timestamps_checks_the_signer_and_never_logs_cmdlet_output(self):
        args = self.root / 'sign-args.json'
        self.env.update(FAKE_SIGN_ARGS=str(args), FAKE_SIGN_FAIL='',
                        AZURE_ARTIFACT_SIGNING_ENDPOINT='https://fixture.example/signing',
                        AZURE_ARTIFACT_SIGNING_ACCOUNT='fixture-account',
                        AZURE_ARTIFACT_SIGNING_CERTIFICATE_PROFILE='fixture-profile')
        self.assertIn('Artifact Signing signed signed.exe',
                      self.artifact('Artifact Signing signs and the named signature checks out', 0))
        recorded = json.loads(args.read_text())
        self.assertEqual(recorded['Endpoint'], 'https://fixture.example/signing')
        self.assertEqual(recorded['Account'], 'fixture-account')
        self.assertEqual(recorded['Profile'], 'fixture-profile')
        self.assertEqual(recorded['Files'], str(self.signed))
        self.assertEqual(recorded['FileDigest'], 'SHA256')
        self.assertEqual(recorded['TimestampRfc3161'], 'http://timestamp.acs.microsoft.com')
        self.assertEqual(recorded['TimestampDigest'], 'SHA256')
        self.assertIs(recorded['ExcludeAzureCliCredential'], False)
        for key, value in recorded.items():
            if key.startswith('Exclude') and key != 'ExcludeAzureCliCredential':
                self.assertIs(value, True, key)
        self.assertEqual(self.signed.read_bytes(), b'fixture +signature')
        uninstaller = self.root / 'nst1A2B.tmp'
        uninstaller.write_bytes(b'uninstaller')
        self.artifact("the uninstaller hook's .tmp file is signed through a .exe copy", 0, uninstaller)
        signed_path = json.loads(args.read_text())['Files']
        self.assertTrue(signed_path.endswith('.exe'), signed_path)
        self.assertEqual(uninstaller.read_bytes(), b'uninstaller +signature')
        self.env['FAKE_SIGN_FAIL'] = '1'
        self.artifact('cmdlet failure: output withheld', 1)
        self.env['FAKE_SIGN_FAIL'] = ''
        self.env['FAKE_SUBJECT'] = 'CN=Some Person, O=Some Person, C=US'
        self.artifact('signed, but not a named signer: failure', 1)
        self.env['FAKE_SUBJECT'] = 'CN=TakeoffPal LLC, O=TakeoffPal LLC, C=US'
        args.unlink()
        self.env.pop('AZURE_ARTIFACT_SIGNING_CERTIFICATE_PROFILE')
        self.artifact('a missing Artifact Signing value: failure', 1)
        self.assertFalse(args.exists())

    @unittest.skipUnless(MAKENSIS, 'needs makensis')
    def test_a_failing_uninstaller_hook_stops_makensis(self):
        base = (f'Name "Fixture"\nOutFile "{self.root}/Fixture.exe"\nSection\nWriteUninstaller "$INSTDIR/u.exe"\n'
                'SectionEnd\nSection "Uninstall"\nSectionEnd\n')
        script = self.root / 'fixture.nsi'
        for hook, expected in (("'exit 7' = 0", 1), ("'exit 0' = 0", 0), ("'exit 7'", 0)):
            script.write_text(base + f'!uninstfinalize {hook}\n')
            self.run_child(f'!uninstfinalize {hook}', [MAKENSIS, '-V2', str(script)], expected)


@unittest.skipUnless(REAL, 'set REAL_WINDOWS=1 on a throwaway Windows runner (it trusts a test certificate)')
class RealWindows(Base):
    def test_real_signatures(self):
        made = self.root / 'made'
        made.mkdir()
        # A small exe, signed by self-signed certificates trusted on this runner only, with and without a timestamp.
        setup = f'''
$ErrorActionPreference = 'Stop'
powershell.exe -NoProfile -Command "Add-Type -TypeDefinition 'public static class P {{ public static void Main() {{}} }}' -OutputAssembly '{made}\\unsigned.exe' -OutputType ConsoleApplication"
if ($LASTEXITCODE) {{ exit 1 }}
$root = [Security.Cryptography.X509Certificates.X509Store]::new('Root', 'LocalMachine')
$root.Open('ReadWrite')
foreach ($pair in @(
    @('llc', 'CN=TakeoffPal LLC, O=TakeoffPal LLC, C=US'),
    @('person', 'CN=Some Person, C=US'),
    @('tim', 'CN=Timothy Dunkin JR, O=Timothy Dunkin JR, C=US'))) {{
    $cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject $pair[1] -CertStoreLocation Cert:\\CurrentUser\\My
    $root.Add($cert)
    foreach ($stamp in 'stamped', 'unstamped') {{
        $file = "{made}\\$($pair[0])-$stamp.exe"
        Copy-Item '{made}\\unsigned.exe' $file
        $extra = if ($stamp -eq 'stamped') {{ @{{ TimestampServer = 'http://timestamp.digicert.com' }} }} else {{ @{{}} }}
        $sig = Set-AuthenticodeSignature -LiteralPath $file -Certificate $cert -HashAlgorithm SHA256 @extra
        if ($sig.Status -ne 'Valid') {{ Write-Error "$file signed as $($sig.Status)" }}
    }}
}}
$root.Close()
'''
        script = self.root / 'make.ps1'
        script.write_text(setup)
        self.run_child('make real signed files', ['pwsh', '-NoProfile', '-File', str(script)], 0)
        self.gate('optional, unsigned: allowed', 0, 'optional', made / 'unsigned.exe')
        self.gate('required, unsigned: refused', 1, 'required', made / 'unsigned.exe')
        self.gate('required, LLC with timestamp: allowed', 0, 'required', made / 'llc-stamped.exe')
        self.gate('optional, LLC without timestamp: refused', 1, 'optional', made / 'llc-unstamped.exe')
        self.gate('optional, another name with timestamp: refused', 1, 'optional', made / 'person-stamped.exe')
        both = ['Timothy Dunkin JR', 'TakeoffPal LLC']
        self.gate('required, both names, unsigned: refused', 1, 'required', made / 'unsigned.exe', signers=both)
        self.gate('required, both names, Timothy Dunkin JR: allowed', 0, 'required', made / 'tim-stamped.exe', signers=both)
        self.gate('required, both names, LLC: allowed', 0, 'required', made / 'llc-stamped.exe', signers=both)
        self.gate('optional, both names, someone else: refused', 1, 'optional', made / 'person-stamped.exe', signers=both)
        self.gate('optional, both names, Timothy Dunkin JR without timestamp: refused', 1, 'optional',
                  made / 'tim-unstamped.exe', signers=both)
        self.gate('required, only Timothy Dunkin JR, LLC signature: refused', 1, 'required', made / 'llc-stamped.exe',
                  signers=['Timothy Dunkin JR'])
        self.gate('policy is only the LLC, Timothy Dunkin JR: refused', 1, 'optional', made / 'tim-stamped.exe')
        microsoft = next(Path(os.environ['ProgramFiles(x86)'], 'Windows Kits/10/bin').glob('*/x64/signtool.exe'))
        self.gate("optional, Microsoft's real signature: refused (not the LLC)", 1, 'optional', microsoft)
        check = [PWSH, '-NoProfile', '-File', '.github/windows/check-signature.ps1', str(microsoft)]
        self.run_child('check-signature accepts Microsoft only as the policy signer', check, 0,
                       cwd=self.checkout(signer='Microsoft Corporation'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
