"""Tests for the bdsp client and CLI against a small fake of the v2 API (standard library only).

    cd clients/python && PYTHONPATH=src python -m unittest discover -s tests
"""
import io
import json
import os
import stat
import tempfile
import threading
import unittest
from contextlib import redirect_stdout, redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlparse

from bdsp.web import ApiError, Client
from bdsp.web import cli, client as client_module

TOKEN = 'bdsp_test_token'
FILES = {'RECORDS': b'a\nb\n', 'waves/100.dat': b'x' * 3000, 'waves/deep/1.dat': b'y'}


class FakeApi(BaseHTTPRequestHandler):
    throttled_once = False
    escape = False

    def log_message(self, *args):
        pass

    def reply(self, status, body, headers=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get('Authorization') != f'Bearer {TOKEN}':
            return self.reply(401, {'detail': 'Invalid, expired or revoked token.'})
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        page = int(query.get('page', 1))
        if url.path == '/api/v2/me/':
            if not FakeApi.throttled_once:
                FakeApi.throttled_once = True
                return self.reply(429, {'detail': 'slow down'}, [('Retry-After', '0')])
            return self.reply(200, {'username': 'george', 'credentialed': True, 'signed_agreements': [],
                                    'token_expires': '2027-02-26T00:00:00+00:00'})
        if url.path == '/api/v2/releases/':
            items = [{'slug': f'ds{n}', 'version': '1.0', 'title': f'Dataset {n}', 'access': 'open',
                      'can_read': True} for n in range((page - 1) * 2, page * 2)]
            host = self.headers.get('Host')
            nxt = f'http://{host}/api/v2/releases/?page={page + 1}&page_size=2' if page < 2 else None
            return self.reply(200, {'next': nxt, 'results': items})
        if url.path == '/api/v2/releases/demo/1.0/files/':
            folder = query.get('path', '').strip('/')
            names = sorted({p[len(folder):].lstrip('/').split('/')[0] for p in FILES
                            if not folder or p.startswith(folder + '/')})
            entries = []
            for name in names:
                path = f'{folder}/{name}'.lstrip('/')
                if path in FILES:
                    entries.append({'type': 'file', 'name': name, 'path': path, 'bytes': len(FILES[path])})
                else:
                    entries.append({'type': 'folder', 'name': name, 'path': path})
            if FakeApi.escape:
                entries.append({'type': 'file', 'name': 'evil', 'path': '../../evil', 'bytes': 1})
            return self.reply(200, {'next': None, 'results': {'path': folder, 'entries': entries}})
        if url.path == '/api/v2/releases/demo/1.0/download/' and query.get('path') not in ('short', 'bad path', 'partial'):
            data = FILES.get(query.get('path', ''))
            return self.reply(200, data) if data is not None else self.reply(404, {'detail': 'No such file.'})
        if url.path == '/api/v2/redirect/':
            return self.reply(302, b'', [('Location', 'http://example.invalid/steal')])
        if url.path == '/api/v2/releases/demo/1.0/download/' and query.get('path') == 'short':
            self.close_connection = True
            self.send_response(200)
            self.send_header('Content-Length', '100')
            self.end_headers()
            self.wfile.write(b'only part')
            return
        if url.path == '/api/v2/releases/demo/1.0/download/' and query.get('path') == 'bad path':
            return self.reply(400, {'path': ['Invalid path: names joined by "/".']})
        if url.path == '/api/v2/releases/demo/1.0/download/' and query.get('path') == 'partial':
            return self.reply(206, b'four', [('Content-Range', 'bytes 0-3/100')])
        if url.path == '/api/v2/relative/':
            if page == 1:
                return self.reply(200, {'next': '?page=2', 'results': [{'n': 1}]})
            return self.reply(200, {'next': None, 'results': [{'n': 2}]})
        if url.path == '/api/v2/slow/':
            return self.reply(429, {'detail': 'slow down'}, [('Retry-After', 'Wed, 21 Oct 2099 07:28:00 GMT')])
        if url.path == '/api/v2/releases/demo/1.0/location/':
            return self.reply(200, {'locations': [{'platform': 'aws-s3', 's3_uri': 's3://arn:aws:s3:x/ap/EEG/'}],
                                    'github': None, 'aws_account_on_file': False,
                                    'how_to_get_access': 'https://bdsp.io/settings/cloud/'})
        self.reply(404, {'detail': 'Not found.'})


class _FakeApiCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), FakeApi)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f'http://127.0.0.1:{cls.server.server_address[1]}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.home = tempfile.mkdtemp()
        patcher = mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': self.home, 'BDSP_URL': self.url,
                                               'BDSP_TOKEN': TOKEN})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(__import__('shutil').rmtree, self.home)
        FakeApi.escape = False
        FakeApi.throttled_once = False

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class BdspTests(_FakeApiCase):

    def test_the_token_is_sent_and_a_429_is_retried(self):
        with mock.patch.object(client_module.time, 'sleep') as sleep:
            self.assertEqual(Client().me()['username'], 'george')
        sleep.assert_called_once_with(0)

    def test_pages_are_followed(self):
        self.assertEqual([r['slug'] for r in Client().releases()], ['ds0', 'ds1', 'ds2', 'ds3'])

    def test_a_bad_token_gives_the_servers_message(self):
        with self.assertRaises(ApiError) as caught:
            Client(token='bdsp_wrong').releases().__next__()
        self.assertEqual((caught.exception.status, caught.exception.message),
                         (401, 'Invalid, expired or revoked token.'))

    def test_no_token(self):
        with mock.patch.dict(os.environ, {'BDSP_TOKEN': ''}):
            with self.assertRaises(ApiError):
                Client()

    def test_login_checks_the_token_and_stores_it_privately(self):
        with mock.patch.dict(os.environ, {'BDSP_TOKEN': ''}), mock.patch('sys.stdin', io.StringIO(TOKEN + '\n')):
            FakeApi.throttled_once = True
            code, out, _ = self.run_cli('login')
        self.assertEqual(code, 0, out)
        path = client_module.token_path()
        self.assertEqual(open(path).read().strip(), TOKEN)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with mock.patch('sys.stdin', io.StringIO('not-a-token\n')):
            code, _, err = self.run_cli('login')
        self.assertEqual(code, 1)
        self.assertIn('bdsp_', err)

    def test_files_and_a_single_download(self):
        code, out, _ = self.run_cli('files', 'demo', '1.0')
        self.assertEqual(code, 0)
        self.assertIn('RECORDS', out)
        self.assertIn('waves', out)
        target = os.path.join(self.home, 'R')
        code, _, _ = self.run_cli('get', 'demo', '1.0', 'RECORDS', '-o', target)
        self.assertEqual((code, open(target, 'rb').read()), (0, FILES['RECORDS']))
        self.assertFalse(os.path.exists(target + '.part'))

    def test_a_folder_downloads_recursively_and_skips_whats_already_there(self):
        target = os.path.join(self.home, 'waves-copy')
        code, out, _ = self.run_cli('get', 'demo', '1.0', 'waves', '-r', '-o', target)
        self.assertEqual(code, 0)
        self.assertEqual(open(os.path.join(target, '100.dat'), 'rb').read(), FILES['waves/100.dat'])
        self.assertEqual(open(os.path.join(target, 'deep', '1.dat'), 'rb').read(), FILES['waves/deep/1.dat'])
        code, out, _ = self.run_cli('get', 'demo', '1.0', 'waves', '-r', '-o', target)
        self.assertIn('already here', out)

    def test_a_server_path_cant_make_it_write_elsewhere(self):
        FakeApi.escape = True
        target = os.path.join(self.home, 'all')
        code, _, err = self.run_cli('get', 'demo', '1.0', '', '-r', '-o', target)
        self.assertEqual(code, 1)
        self.assertIn('Refusing an unsafe path', err)
        self.assertFalse(os.path.exists(os.path.join(self.home, 'evil')))

    def test_where(self):
        code, out, _ = self.run_cli('where', 'demo', '1.0')
        self.assertEqual(code, 0)
        self.assertIn('aws s3 ls s3://arn:aws:s3:x/ap/EEG/', out)
        self.assertIn('/settings/cloud/', out)

    def test_a_missing_file_is_a_clear_error(self):
        code, _, err = self.run_cli('get', 'demo', '1.0', 'nope', '-o', os.path.join(self.home, 'n'))
        self.assertEqual(code, 1)
        self.assertIn('No such file.', err)
        self.assertFalse(os.path.exists(os.path.join(self.home, 'n.part')))


class SecurityTests(_FakeApiCase):
    """Codex review of PR #79: the token never leaves the site, and downloads never write through links."""

    def test_a_redirect_is_refused_so_the_token_stays_here(self):
        with self.assertRaises(ApiError) as caught:
            Client()._get('/api/v2/redirect/')
        self.assertIn('Refusing to follow a redirect', caught.exception.message)

    def test_plain_http_is_refused_except_for_a_local_server(self):
        with self.assertRaises(ApiError):
            Client(url='http://bdsp.example.org')
        Client(url='http://localhost:8000')   # a local test server is fine
        with mock.patch.dict(os.environ, {'BDSP_ALLOW_HTTP': '1'}):
            Client(url='http://bdsp.example.org')

    def test_a_next_link_to_another_site_is_not_followed(self):
        with self.assertRaises(ApiError) as caught:
            Client()._get_url('https://example.invalid/api/v2/releases/?page=2')
        self.assertIn('another site', caught.exception.message)

    def test_a_link_inside_the_target_folder_is_refused(self):
        target = os.path.join(self.home, 'out')
        elsewhere = os.path.join(self.home, 'elsewhere')
        os.makedirs(target)
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(target, 'deep'))
        code, _, err = self.run_cli('get', 'demo', '1.0', 'waves', '-r', '-o', target)
        self.assertEqual(code, 1)
        self.assertIn('through a link', err)
        self.assertEqual(os.listdir(elsewhere), [])

    def test_a_link_at_the_destination_is_refused(self):
        victim = os.path.join(self.home, 'victim')
        with open(victim, 'w') as f:
            f.write('keep me')
        link = os.path.join(self.home, 'R')
        os.symlink(victim, link)
        code, _, err = self.run_cli('get', 'demo', '1.0', 'RECORDS', '-o', link)
        self.assertEqual(code, 1)
        self.assertEqual(open(victim).read(), 'keep me')

    def test_a_short_download_is_not_published_and_leaves_nothing(self):
        target = os.path.join(self.home, 'short.dat')
        with open(target, 'w') as f:
            f.write('the complete old copy')
        with self.assertRaises(Exception):
            Client().download('demo', '1.0', 'short', target)
        self.assertEqual(open(target).read(), 'the complete old copy')
        self.assertEqual([n for n in os.listdir(self.home) if n.endswith('.part')], [])

    def test_replacing_a_readable_token_file_keeps_the_new_one_private(self):
        path = client_module.token_path()
        os.makedirs(os.path.dirname(path))
        with open(path, 'w') as f:
            f.write('old')
        os.chmod(path, 0o644)
        client_module.save_token('bdsp_new')
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(open(path).read().strip(), 'bdsp_new')

    def test_get_r_into_the_current_folder(self):
        cwd = os.getcwd()
        os.chdir(self.home)
        self.addCleanup(os.chdir, cwd)
        code, out, err = self.run_cli('get', 'demo', '1.0', 'waves', '-r', '-o', '.')
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.isfile(os.path.join(self.home, '100.dat')))

    def test_a_long_or_dated_retry_after_is_reported_not_retried_early(self):
        with mock.patch.object(client_module.time, 'sleep') as sleep, self.assertRaises(ApiError) as caught:
            Client()._get('/api/v2/slow/')
        sleep.assert_not_called()
        self.assertEqual(caught.exception.status, 429)

    def test_an_unrequested_partial_response_is_not_published(self):
        target = os.path.join(self.home, 'whole.dat')
        with open(target, 'w') as f:
            f.write('the complete copy')
        with self.assertRaises(ApiError):
            Client().download('demo', '1.0', 'partial', target)
        self.assertEqual(open(target).read(), 'the complete copy')

    def test_a_relative_next_link_is_read_against_its_own_page(self):
        self.assertEqual([r['n'] for r in Client()._pages('/api/v2/relative/', {})], [1, 2])

    def test_port_zero_is_refused(self):
        with self.assertRaises(ApiError):
            Client()._get_url(self.url.rsplit(':', 1)[0] + ':0/api/v2/me/')

    def test_a_reparse_point_counts_as_a_link(self):
        from bdsp.web.client import redirects_elsewhere
        folder = os.path.join(self.home, 'plain')
        os.makedirs(folder)
        self.assertFalse(redirects_elsewhere(folder))
        self.assertFalse(redirects_elsewhere(os.path.join(self.home, 'missing')))
        fake = mock.Mock(st_mode=0o40755, st_file_attributes=0x400)   # a Windows junction, as lstat reports it
        with mock.patch.object(os, 'lstat', return_value=fake):
            self.assertTrue(redirects_elsewhere(folder))

    def test_field_errors_are_shown(self):
        code, _, err = self.run_cli('get', 'demo', '1.0', 'bad path', '-o', os.path.join(self.home, 'x'))
        self.assertEqual(code, 1)
        self.assertIn('Invalid path', err)


if __name__ == '__main__':
    unittest.main()
