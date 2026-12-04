"""The bdsp.io API v2, with a personal token (Settings → API on bdsp.io). Standard library only.

    from bdsp.web import Client
    client = Client()                       # the token from BDSP_TOKEN or ~/.config/bdsp/token
    for release in client.releases(accessible=True):
        print(release['slug'], release['version'], release['title'])
    client.download('hsp', '3.0', 'RECORDS', 'RECORDS')
"""
import email.utils
import json
import os
import shutil
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = 'https://bdsp.io'
USER_AGENT = 'bdsp-python/0.6.0 (bdsp.web)'
MAX_WAIT_SECONDS = 60
LOCAL_HOSTS = ('localhost', '127.0.0.1', '::1')


def token_path():
    base = os.environ.get('XDG_CONFIG_HOME') or os.path.join(os.path.expanduser('~'), '.config')
    return os.path.join(base, 'bdsp', 'token')


def save_token(token):
    """Store the token for later runs, readable by its owner only: written to a new owner-only file beside it,
    then moved into place, so an older file's permissions or a link there never matter."""
    path = token_path()
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=folder, prefix='.token-')   # created 0600, exclusively
    try:
        with os.fdopen(descriptor, 'w') as f:
            f.write(token.strip() + '\n')
        os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(temporary, path)
    except BaseException:
        _remove_quietly(temporary)
        raise
    return path


def load_token():
    token = os.environ.get('BDSP_TOKEN', '').strip()
    if token:
        return token
    try:
        with open(token_path()) as f:
            return f.read().strip()
    except FileNotFoundError:
        return ''


def redirects_elsewhere(path):
    """Whether `path` is a link of any kind: a symbolic link, or on Windows a junction or other reparse point (which
    os.path.islink misses on Python 3.9). A path that doesn't exist yet doesn't."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)   # REPARSE_POINT


def _remove_quietly(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(f'{status}: {message}')
        self.status, self.message = status, message


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """The API never redirects; following one would send the token to wherever it points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ApiError(code, f'Refusing to follow a redirect to {newurl} (it would carry your token)')


def _origin(url):
    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        raise ApiError(400, f'Invalid address: {url}') from None
    if port == 0:
        raise ApiError(400, f'Invalid port in {url}')
    return parts.scheme, parts.hostname, port if port is not None else {'https': 443, 'http': 80}.get(parts.scheme)


def _error_message(error):
    """The server's reason: DRF's 'detail', or field errors such as {'path': ['Invalid path…']}."""
    try:
        body = json.loads(error.read().decode() or 'null')
    except (ValueError, UnicodeDecodeError):
        return error.reason
    if isinstance(body, dict):
        if body.get('detail'):
            return str(body['detail'])
        fields = ['{}: {}'.format(k, ' '.join(map(str, v)) if isinstance(v, list) else v) for k, v in body.items()]
        return '; '.join(fields) or error.reason
    if isinstance(body, list):
        return ' '.join(map(str, body)) or error.reason
    return error.reason


def _retry_after(value):
    """Seconds to wait from a Retry-After header: a number, or an HTTP date. None if it can't be read."""
    if not value:
        return None
    try:
        return max(0, int(value))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0, int(when.timestamp() - time.time()) + 1)


class Client:
    """One account's view of bdsp.io. Waits and retries when the server says to slow down (429, Retry-After)."""

    def __init__(self, token=None, url=None, max_retries=3):
        self.token = token or load_token()
        if not self.token:
            raise ApiError(401, 'No token. Create one on bdsp.io (Settings → API), then run: bdsp login')
        self.url = (url or os.environ.get('BDSP_URL') or DEFAULT_URL).rstrip('/')
        scheme, host, _ = _origin(self.url)
        if scheme != 'https' and not (scheme == 'http' and (host in LOCAL_HOSTS
                                                            or os.environ.get('BDSP_ALLOW_HTTP') == '1')):
            raise ApiError(400, f'{self.url} is not HTTPS; the token would travel unencrypted '
                                '(set BDSP_ALLOW_HTTP=1 only for a local test server)')
        self.max_retries = max_retries
        self._opener = urllib.request.build_opener(_NoRedirects)

    def _open_url(self, url):
        if _origin(url) != _origin(self.url):
            raise ApiError(400, f'Refusing to send the token to another site: {url}')
        request = urllib.request.Request(url, headers={
            'Authorization': f'Bearer {self.token}', 'Accept': 'application/json', 'User-Agent': USER_AGENT})
        for attempt in range(self.max_retries + 1):
            try:
                return self._opener.open(request, timeout=60)
            except urllib.error.HTTPError as error:
                with error:
                    if error.code == 429:
                        wait = _retry_after(error.headers.get('Retry-After'))
                        wait = 5 if wait is None else wait
                        if wait <= MAX_WAIT_SECONDS and attempt < self.max_retries:
                            time.sleep(wait)
                            continue
                        raise ApiError(429, f'Too many requests; the server asks to wait {wait} s') from None
                    message = _error_message(error)
                raise ApiError(error.code, message) from None

    def _open(self, path, params=None):
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, '')})
        return self._open_url(self.url + path + ('?' + query if query else ''))

    def _get_url(self, url):
        with self._open_url(url) as response:
            return json.loads(response.read().decode())

    def _get(self, path, params=None):
        with self._open(path, params) as response:
            return json.loads(response.read().decode())

    def _pages(self, path, params, key=None):
        """Every item of a paginated list, following the server's own `next` link (same site only)."""
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, '')})
        page_url = self.url + path + ('?' + query if query else '')
        while True:
            body = self._get_url(page_url)
            results = body['results']
            yield from (results[key] if key else results)
            if not body.get('next'):
                return
            page_url = urllib.parse.urljoin(page_url, body['next'])   # relative to the page it came from

    @staticmethod
    def _release(slug, version):
        return f'/api/v2/releases/{urllib.parse.quote(slug, safe="")}/{urllib.parse.quote(version, safe="")}'

    def me(self):
        """The account: name, credentialed or not, signed agreements, the token's expiry."""
        return self._get('/api/v2/me/')

    def releases(self, accessible=False, latest=False, q=None, modality=None, recording_type=None):
        """Published releases, each with `can_read` for this account."""
        return self._pages('/api/v2/releases/', {'accessible': '1' if accessible else None,
                                                 'latest': '1' if latest else None, 'q': q, 'modality': modality,
                                                 'recording_type': recording_type, 'page_size': 500})

    def files(self, slug, version, path=''):
        """One folder of a readable release: its folders, then its files (name, path, bytes, modified)."""
        return self._pages(self._release(slug, version) + '/files/', {'path': path, 'page_size': 1000}, 'entries')

    def location(self, slug, version):
        """Where a readable release keeps its data: S3 locations for this account, GitHub, the website's files."""
        return self._get(self._release(slug, version) + '/location/')

    def download(self, slug, version, path, destination):
        """Save one file of a readable release to `destination`. It's written to a new, randomly named file beside
        it and moved into place only when every advertised byte has arrived; a link at `destination` is refused."""
        destination = os.path.abspath(destination)
        if redirects_elsewhere(destination):
            raise ApiError(400, f'Refusing to write through a link: {destination}')
        folder = os.path.dirname(destination)
        descriptor, temporary = tempfile.mkstemp(dir=folder, prefix='.bdsp-', suffix='.part')
        try:
            with os.fdopen(descriptor, 'wb') as out, \
                    self._open(self._release(slug, version) + '/download/', {'path': path}) as response:
                if response.status != 200:   # a full-file request; a 206 (or anything else) is not the file
                    raise ApiError(502, f'Unexpected response {response.status} for {path}')
                expected = response.headers.get('Content-Length')
                received = 0
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    received += len(chunk)
            if expected is not None and received != int(expected):
                raise ApiError(502, f'The download of {path} stopped early ({received} of {expected} bytes)')
            os.replace(temporary, destination)
        except BaseException:
            _remove_quietly(temporary)
            raise
        return destination
