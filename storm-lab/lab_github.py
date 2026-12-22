"""Narrow GitHub REST adapter for the fixed Storm repository.

Only the local service credential authorizes writes. No token, response body,
redirect target or exception from the transport is included in public errors.
"""
from http.client import HTTPSConnection, HTTPException
import json
from pathlib import Path
import re
import threading

HOST = 'api.github.com'
REPO = 'Totomosic/Storm'
ROOT = '/repos/' + REPO
BASE_REF = 'codex'
TIMEOUT = 10
PAGE_SIZE = 100
MAX_PAGES = 100
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
SHA = re.compile(r'[0-9a-fA-F]{40}\Z', re.ASCII)


class GitHubError(RuntimeError):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def _positive_int(value):
    return type(value) is int and value > 0


def _number(value):
    if not _positive_int(value):
        raise GitHubError('PR number must be a positive integer.', 400)
    return value


def _repo(value):
    if not isinstance(value, dict):
        return None
    name = value.get('full_name')
    return name if isinstance(name, str) else None


def _same_repo(name):
    return isinstance(name, str) and name.casefold() == REPO.casefold()


def _normalize(raw):
    if not isinstance(raw, dict) or not _positive_int(raw.get('number')):
        raise GitHubError('GitHub returned invalid PR data.')
    head, base = raw.get('head'), raw.get('base')
    if not isinstance(head, dict) or not isinstance(base, dict):
        raise GitHubError('GitHub returned invalid PR data.')
    number = raw['number']
    title, state, draft = raw.get('title'), raw.get('state'), raw.get('draft')
    head_sha, base_sha = head.get('sha'), base.get('sha')
    head_repo, base_ref = _repo(head.get('repo')), base.get('ref')
    if not isinstance(title, str) or state not in ('open', 'closed') or type(draft) is not bool:
        raise GitHubError('GitHub returned invalid PR data.')
    if not isinstance(base_ref, str):
        raise GitHubError('GitHub returned invalid PR data.')
    # Null/missing repo occurs for deleted heads; never fetch or build these.
    # URLs are generated locally, rather than trusting remote links.
    reason = None
    if not _same_repo(head_repo):
        reason = 'PR head must be in the Storm repository (forks are unsupported).'
    elif not _same_repo(_repo(base.get('repo'))) or base_ref != BASE_REF:
        reason = 'PR must target the Storm codex branch.'
    elif not isinstance(head_sha, str) or not SHA.fullmatch(head_sha) or not isinstance(base_sha, str) or not SHA.fullmatch(base_sha):
        reason = 'PR does not identify both full commit SHAs.'
    elif state != 'open':
        reason = 'PR is closed.'
    return dict(number=number, title=title, url=f'https://github.com/{REPO}/pull/{number}',
                head_sha=head_sha.lower() if isinstance(head_sha, str) else None,
                head_repo=head_repo, base_ref=base_ref,
                base_sha=base_sha.lower() if isinstance(base_sha, str) else None,
                state=state, draft=draft, supported=reason is None, reason=reason)


class GitHub:
    def __init__(self, token_path=Path('/etc/storm-lab/github-token')):
        self.token_path = Path(token_path)
        self._comment_lock = threading.Lock()

    def _token(self):
        try:
            with self.token_path.open('rb') as file:
                value = file.read(4097)
        except FileNotFoundError:
            return None
        except OSError:
            raise GitHubError('GitHub credential cannot be read.') from None
        value = value.strip()
        if not value:
            return None
        if len(value) > 4096 or not re.fullmatch(rb'[!-~]+', value):
            raise GitHubError('GitHub credential is invalid.')
        return value.decode('ascii')

    def available(self):
        try:
            return self._token() is not None
        except GitHubError:
            return False

    def _request(self, method, path, token=None, payload=None):
        # Only methods call this helper with locally constructed paths. Fixed
        # authority, default certificate validation, no proxy/redirect logic.
        headers = {'Accept': 'application/vnd.github+json',
                   'X-GitHub-Api-Version': '2022-11-28',
                   'User-Agent': 'Storm-Lab'}
        if token is not None:
            headers['Authorization'] = 'Bearer ' + token
        body = None
        if payload is not None:
            headers['Content-Type'] = 'application/json'
            body = json.dumps(payload, ensure_ascii=True).encode('utf-8')
        conn = HTTPSConnection(HOST, timeout=TIMEOUT)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            expected = 201 if method == 'POST' else 200
            if response.status != expected:
                raise GitHubError('GitHub API request failed.')
            data = response.read(MAX_RESPONSE_BYTES + 1)
            if len(data) > MAX_RESPONSE_BYTES:
                raise GitHubError('GitHub response exceeded the size limit.')
            return json.loads(data), response.getheader('Link', '')
        except (OSError, HTTPException, ValueError, UnicodeError):
            raise GitHubError('GitHub API request failed.') from None
        finally:
            conn.close()

    def _pages(self, path, token, query=''):
        # Never use an API-supplied next URL. Construct the next page using
        # only the known endpoint and an integer, including for full pages
        # when the Link header is missing.
        for page in range(1, MAX_PAGES + 1):
            result, link = self._request('GET', f'{path}?{query}per_page={PAGE_SIZE}&page={page}', token)
            if not isinstance(result, list):
                raise GitHubError('GitHub returned invalid list data.')
            yield from result
            if len(result) < PAGE_SIZE and not re.search(r'rel\s*=\s*"next"', link):
                return
        raise GitHubError('GitHub pagination limit reached.')

    def list_open(self):
        token = self._token()
        return [_normalize(raw) for raw in self._pages(ROOT + '/pulls', token, 'state=open&')]

    def get_pr(self, number):
        number = _number(number)
        raw, _ = self._request('GET', f'{ROOT}/pulls/{number}', self._token())
        pr = _normalize(raw)
        if pr['number'] != number:
            raise GitHubError('GitHub returned a mismatched PR.')
        return pr

    def _identity(self, token):
        if token is None:
            raise GitHubError('GitHub commenting credential is not configured.')
        user, _ = self._request('GET', '/user', token)
        if not isinstance(user, dict) or not _positive_int(user.get('id')):
            raise GitHubError('Unable to verify the GitHub commenting identity.')
        return user['id']

    def check_identity(self):
        """Validate the configured token, without a write or permission probe."""
        return self._identity(self._token())

    @staticmethod
    def _comment_id(raw):
        if not isinstance(raw, dict) or not _positive_int(raw.get('id')):
            raise GitHubError('GitHub returned invalid comment data.')
        return raw['id']

    def ensure_comment(self, number, marker, body):
        """Find this authenticated user's existing marker, or post once.

        A failed POST has an ambiguous outcome: the next explicit attempt
        must do the full lookup again, not blindly retry the POST.
        """
        number = _number(number)
        if (not isinstance(marker, str) or not marker.strip() or len(marker) > 1024
                or '\n' in marker or '\r' in marker
                or not isinstance(body, str) or not body.strip()):
            raise GitHubError('Comment marker or body is invalid.', 400)
        if marker not in body:
            body = body + '\n\n' + marker
        if len(body) > 65536:
            raise GitHubError('Comment exceeds the size limit.', 400)
        with self._comment_lock:
            token = self._token()
            identity = self._identity(token)
            path = f'{ROOT}/issues/{number}/comments'
            for raw in self._pages(path, token):
                if not isinstance(raw, dict):
                    raise GitHubError('GitHub returned invalid comment data.')
                author = raw.get('user')
                content = raw.get('body')
                if isinstance(author, dict) and type(author.get('id')) is int and author['id'] == identity:
                    if not isinstance(content, str):
                        raise GitHubError('GitHub returned invalid comment data.')
                    if marker in content:
                        return self._comment_id(raw)
            raw, _ = self._request('POST', path, token, {'body': body})
            return self._comment_id(raw)
