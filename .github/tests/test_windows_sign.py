"""Windows signing self-test: windows-sign.yml, .github/windows/*.ps1 and Ship's Windows gate, with no secret and no
release touched.

  uv run --no-project --with pyyaml==6.0.2 python -I .github/tests/test_windows_sign.py

Fixtures (Linux, pwsh and makensis on PATH; Authenticode, signtool and CodeSignTool stubbed): no eSigner secret ->
the sign job skips and succeeds; some -> it fails; all -> it signs. Ship's gate follows signing-policy.json and the file,
never which secrets exist. CodeSignTool's output, which may echo the credentials, never reaches the log.
Real (Windows runner, REAL_WINDOWS=1): real Authenticode signatures. A self-signed "TakeoffPal LLC" certificate, trusted
on that throwaway runner only, signs a small exe with and without a timestamp; Ship's actual gate and check-signature.ps1
accept only the timestamped LLC signature, refuse an unsigned file under "required", and refuse Microsoft's real,
valid signature because it is not the LLC's.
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

    def checkout(self, windows='optional', signer='TakeoffPal LLC'):
        """A copy of the checkout's .github whose signing-policy.json says `windows` and `signer`."""
        copy = self.root / 'checkout'
        shutil.rmtree(copy, ignore_errors=True)
        shutil.copytree(REPO / '.github', copy / '.github')
        policy = copy / '.github/signing-policy.json'
        policy.write_text(json.dumps({**json.loads(policy.read_text()), 'windows': windows, 'signer': signer}))
        return copy

    def gate(self, label, expected, windows, setup, prefix=''):
        """Ship's actual Windows gate step on `setup`, as the check job runs it (cwd = the checkout)."""
        shutil.copyfile(setup, self.root / 'in/TakeoffPal-Setup.exe')
        script = self.root / 'gate.ps1'
        script.write_text(prefix + GATE['run'])
        return self.run_child(label, [PWSH, '-NoProfile', '-File', str(script)], expected, cwd=self.checkout(windows))


@unittest.skipUnless(PWSH and os.name != 'nt', 'fixtures need pwsh on Linux')
class Fixtures(Base):
    def setUp(self):
        super().setUp()
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        tool = bin_dir / 'signtool'  # records its arguments; FAKE_SIGNTOOL_EXIT decides
        tool.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$FAKE_SIGNTOOL_ARGS"\nexit "${FAKE_SIGNTOOL_EXIT:-0}"\n')
        tool.chmod(0o755)
        self.env['PATH'] = f'{bin_dir}{os.pathsep}{self.env["PATH"]}'
        self.env.update(FAKE_SIGNTOOL_ARGS=str(self.root / 'signtool-args'), FAKE_STATUS='Valid', FAKE_STAMPED='1',
                        FAKE_SUBJECT='CN=TakeoffPal LLC, O=TakeoffPal LLC, L=Fixture, S=Florida, C=US')
        self.signed = self.root / 'signed.exe'
        self.signed.write_bytes(b'fixture')
        self.unsigned = self.root / 'unsigned.exe'
        self.unsigned.write_bytes(b'fixture')

    def test_sign_job_skips_without_secrets_and_fails_on_some(self):
        script = self.root / 'ready.sh'
        script.write_text(READY['run'])
        output = self.root / 'output'
        self.env['GITHUB_OUTPUT'] = str(output)
        for has, expected, sign in (('false false false false', 0, 'sign=false'),
                                    ('true true true true', 0, 'sign=true'),
                                    ('true false false false', 1, None), ('true true true false', 1, None),
                                    ('false false false true', 1, None)):
            output.write_text('')
            self.env['HAS'] = has
            self.run_child(f'secrets set: {has}', ['bash', '-e', str(script)], expected)
            self.assertEqual(output.read_text().strip() or None, sign)
        # The flags are the workflow's own `secrets.X != ''` for exactly the four names, in that order.
        self.assertEqual(READY['env']['HAS'], ' '.join(f"${{{{ secrets.{n} != '' }}}}" for n in SECRETS))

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
        self.assertIn("' = 0\"", holders[0]['run'])  # a failing uninstaller hook stops makensis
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
        self.assertEqual((self.root / 'signtool-args').read_text().split()[:4], ['verify', '/pa', '/tw', '/v'])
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
        self.env['FAKE_STATUS'] = 'Valid'
        self.env['FAKE_SIGNTOOL_EXIT'] = '1'
        self.gate('signtool verify fails: refused', 1, 'optional', self.signed, stub)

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
        self.fake_java(text='Error: invalid credentials')
        self.esigner('exit 0 with an error line: failure, output withheld', 1)
        self.fake_java(text='Done')
        self.esigner('exit 0 without the success line: failure', 1)
        self.fake_java(code=1)
        self.esigner('exit 1: failure, output withheld', 1)
        self.fake_java()
        self.env['FAKE_SUBJECT'] = 'CN=Some Person, O=Some Person, C=US'
        self.esigner('signed, but not by the LLC: failure', 1)
        self.env['FAKE_SUBJECT'] = 'CN=TakeoffPal LLC, O=TakeoffPal LLC, C=US'
        self.env.pop('ES_TOTP_SECRET')
        self.esigner('a missing eSigner value: failure', 1)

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
foreach ($pair in @(@('llc', 'CN=TakeoffPal LLC, O=TakeoffPal LLC, C=US'), @('person', 'CN=Some Person, C=US'))) {{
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
        microsoft = next(Path(os.environ['ProgramFiles(x86)'], 'Windows Kits/10/bin').glob('*/x64/signtool.exe'))
        self.gate("optional, Microsoft's real signature: refused (not the LLC)", 1, 'optional', microsoft)
        check = [PWSH, '-NoProfile', '-File', '.github/windows/check-signature.ps1', str(microsoft)]
        self.run_child('check-signature accepts Microsoft only as the policy signer', check, 0,
                       cwd=self.checkout(signer='Microsoft Corporation'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
