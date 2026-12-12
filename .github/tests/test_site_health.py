"""Site health's check (its Python from site-health.yml) against stubbed pages; no network, no secrets.

  uv run --no-project --with pyyaml==6.0.2 python -I .github/tests/test_site_health.py

Built from the Dec 11 2026 review: a download page missing the Mac installer passed (only the link count was checked),
and {"ok": true} with a space failed the sign-up check."""
import io
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import yaml

REPO = Path(__file__).resolve().parents[2]
BODY = yaml.safe_load((REPO / '.github/workflows/site-health.yml').read_text())['jobs']['health']['steps'][0]['run']
LATEST = 'https://github.com/Timothy-design77/takeoffpal-releases/releases/latest/download/'
LINUX_TGZ, APPIMAGE = 'TakeoffPal-Linux-x86_64.tar.gz', 'TakeoffPal-Linux-x86_64.AppImage'


def page(*names, attribute='href'):
    return ''.join(f'<a {attribute}="{LATEST}{n}">x</a>' for n in names)


def beta(*names):  # the beta page gates its buttons: data-href, not href
    return page(*names, attribute='data-href')


class Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def site(register='{"ok":true}', site_download=None, beta=None, pages=None, missing_asset=None):
    full = ('TakeoffPal-Setup.exe', 'TakeoffPal-Mac-arm64.dmg')
    answers = {
        'https://takeoffpal.com/register': 'ok',
        'https://takeoffpal.com/download': site_download if site_download is not None else page(*full, LINUX_TGZ),
        'https://takeoffpal-beta.vercel.app/download': (beta if beta is not None else globals()['beta'](*full, APPIMAGE))
        + '<div data-accept="trial" data-versions="{&quot;terms&quot;:&quot;1&quot;}"></div>',
        'https://timothy-design77.github.io/takeoffpal-releases/': pages if pages is not None else page(*full, LINUX_TGZ),
        'https://takeoffpal.com/api/register?health=1': register,
        'https://takeoffpal.com/api/accept': '{"ok":true}',
    }

    def urlopen(request, timeout):
        url = request.full_url
        if url.startswith(LATEST):
            if url.endswith('/' + str(missing_asset)):
                raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
            return Response(b'')
        return Response(answers[url].encode())
    return urlopen


def run(urlopen):
    with mock.patch.object(urllib.request, 'urlopen', urlopen), mock.patch('time.sleep'), \
            mock.patch('sys.stdout', new_callable=io.StringIO) as out:
        try:
            exec(compile(BODY, 'site-health.yml', 'exec'), {})
        except SystemExit as stop:
            return stop.code, out.getvalue()
    return 0, out.getvalue()


class SiteHealth(unittest.TestCase):
    def test_live_site_shape_passes(self):
        self.assertEqual(run(site())[0], 0)

    def test_ok_true_with_a_space_passes(self):
        self.assertEqual(run(site(register='{"ok": true}'))[0], 0)

    def test_register_not_ok_fails(self):
        for text in ('{"ok":false}', '{"ok":"true"}', '<html>', '[]', ''):
            with self.subTest(text=text):
                self.assertEqual(run(site(register=text))[0], 1)

    def test_page_missing_the_mac_installer_fails(self):
        # the review's case: three links, but a checksum in place of the Mac installer
        for where in ('site_download', 'beta', 'pages'):
            with self.subTest(where=where):
                linux, links = (APPIMAGE, beta) if where == 'beta' else (LINUX_TGZ, page)
                code, out = run(site(**{where: links('TakeoffPal-Setup.exe', 'TakeoffPal-Setup.exe.sha256', linux)}))
                self.assertEqual(code, 1)
                self.assertIn("does not link ['TakeoffPal-Mac-arm64.dmg']", out)

    def test_release_missing_an_asset_fails(self):
        code, out = run(site(missing_asset='TakeoffPal-Mac-arm64.dmg'))
        self.assertEqual(code, 1)
        self.assertIn('TakeoffPal-Mac-arm64.dmg answered 404', out)

    def test_commented_out_mac_link_fails(self):
        mac = page('TakeoffPal-Mac-arm64.dmg')
        code, out = run(site(pages=page('TakeoffPal-Setup.exe', LINUX_TGZ) + f'<!-- {mac} -->'))
        self.assertEqual(code, 1)
        self.assertIn("does not link ['TakeoffPal-Mac-arm64.dmg']", out)

    def test_mac_link_with_extra_path_fails(self):
        broken = f'<a href="{LATEST}TakeoffPal-Mac-arm64.dmg/missing">x</a>'
        self.assertEqual(run(site(pages=page('TakeoffPal-Setup.exe', LINUX_TGZ) + broken))[0], 1)

    def test_extra_linked_installer_that_404s_fails(self):
        extra = 'TakeoffPal-Mac-x86_64.dmg'
        code, out = run(site(pages=page('TakeoffPal-Setup.exe', 'TakeoffPal-Mac-arm64.dmg', LINUX_TGZ, extra),
                             missing_asset=extra))
        self.assertEqual(code, 1)
        self.assertIn(f'{extra} answered 404', out)

    def test_coming_soon_fails(self):
        self.assertEqual(run(site(pages='Coming soon'))[0], 1)


if __name__ == '__main__':
    unittest.main()
