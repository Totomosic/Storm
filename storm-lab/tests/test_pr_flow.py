"""Integration tests with local HTTP and durable SQLite, no GitHub or engines."""
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from lab_github import GitHubError
from server import Lab, Web

BASE = 'a' * 40
HEAD = 'b' * 40
MOVED = 'c' * 40


class FakeGitHub:
    def __init__(self):
        self.configured = True
        self.identity_valid = True
        self.pr = dict(number=7, title='Pending improvement', url='https://github.com/Totomosic/Storm/pull/7',
                       head_sha=HEAD, head_repo='Totomosic/Storm', base_ref='codex', base_sha=BASE,
                       state='open', draft=False, supported=True, reason=None)
        self.lock = threading.Lock()
        self.calls = []
        self.posts = {}
        self.lose_final_response = False

    def available(self):
        return self.configured

    def check_identity(self):
        if not self.identity_valid:
            raise GitHubError('Identity could not be verified.')
        return 1

    def list_open(self):
        return [self.get_pr(7)]

    def get_pr(self, number):
        assert number == 7
        return dict(self.pr)

    def ensure_comment(self, number, marker, body):
        assert number == 7
        with self.lock:
            self.calls.append(marker)
            if marker in self.posts:
                return self.posts[marker][0]
            self.posts[marker] = (len(self.posts) + 100, body)
            if self.lose_final_response and ':final ' in marker:
                raise GitHubError('Delivery response was lost.')
            return self.posts[marker][0]


class PRFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.token = 'T' * 40
        self.github = FakeGitHub()
        self.build_gate = threading.Event()
        self.match_gate = threading.Event()
        self.build_gate.set()
        self.match_gate.set()
        self.build_calls = []
        self.fail_build = False
        self.start()

    def start(self):
        def build(data, sha, log, cancel, on_resolved):
            self.build_calls.append(sha)
            meta = {'baseline': {'sha': BASE}, 'candidate': {'sha': sha}}
            on_resolved(meta)
            while not self.build_gate.wait(.01):
                if cancel():
                    raise InterruptedError('cancelled')
            if self.fail_build:
                raise RuntimeError('Compiler failed')
            return 'baseline-engine', 'candidate-engine', meta

        def matches(base, candidate, cfg, path, report, cancel):
            while not self.match_gate.wait(.01):
                if cancel():
                    return {'status': 'cancelled', 'controls': []}
            result = {'status': 'complete', 'controls': [],
                      'completed_games': 0, 'total_games': 0}
            (path/'results.json').write_text(json.dumps(result))
            (path/'matches.pgn').write_text('[Result "*"]')
            return result

        self.lab = Lab(self.tmp.name, self.token, build, matches, min_free=0, github=self.github)
        self.web = Web(('127.0.0.1', 0), self.lab)
        self.thread = threading.Thread(target=self.web.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:' + str(self.web.server_port)

    def stop(self):
        self.web.shutdown()
        self.web.server_close()
        self.lab.close()
        self.thread.join(3)

    def tearDown(self):
        self.build_gate.set()
        self.match_gate.set()
        self.stop()
        self.tmp.cleanup()

    def req(self, path, body=None, auth=True):
        headers = {'Authorization': 'Bearer ' + self.token} if auth else {}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(self.base + '/api/v1/' + path, headers=headers,
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def submit(self, **kwargs):
        return self.req('jobs', {'pr_number': 7, 'expected_head_sha': HEAD,
                                 'pairs': 1, 'times_ms': [100], **kwargs})

    def accepted(self):
        code, body = self.submit()
        self.assertEqual(code, 201, body)
        return body['id']

    def wait(self, job, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            code, body = self.req('jobs/' + job)
            self.assertEqual(code, 200, body)
            if predicate(body):
                return body
            time.sleep(.02)
        self.fail(body)

    def sent(self, job):
        return self.wait(job, lambda j: j['comments']['final']['state'] == 'sent')

    def marker(self, job, phase):
        return f'<!-- storm-lab:{job}:{phase} -->'

    def body(self, job, phase):
        return self.github.posts[self.marker(job, phase)][1]

    def test_auth_credentials_and_submission_validation(self):
        self.assertEqual(self.req('pulls', auth=False)[0], 401)
        self.github.configured = False
        self.assertEqual(self.req('pulls'), (200, {'pulls': [self.github.pr], 'comments_configured': False}))
        self.assertEqual(self.submit()[0], 503)
        self.github.configured = True
        self.github.identity_valid = False
        self.assertEqual(self.submit()[0], 503)
        self.github.identity_valid = True
        self.assertEqual(self.submit(candidate=HEAD)[0], 400)
        self.assertEqual(self.submit(expected_head_sha='bbbbbbb')[0], 400)
        self.assertEqual(self.submit(pr_number=True)[0], 400)
        self.assertEqual(self.submit(expected_head_sha=MOVED)[0], 409)
        self.github.pr.update(supported=False, head_repo='fork/Storm', reason='Unsupported fork.')
        self.assertEqual(self.submit()[0], 409)
        self.assertFalse(self.github.posts)

    def test_two_comments_with_build_callback_and_final_metadata(self):
        job = self.accepted()
        final = self.sent(job)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual(final['config']['candidate'], HEAD)
        self.assertEqual(final['metadata']['candidate_sha'], HEAD)
        self.assertEqual(final['metadata']['baseline_sha'], BASE)
        self.assertEqual(final['comments']['start']['state'], 'sent')
        self.assertEqual(self.github.calls, [self.marker(job, 'start'), self.marker(job, 'final')])
        self.assertIn(HEAD, self.body(job, 'start'))
        self.assertIn(HEAD, self.body(job, 'final'))
        self.assertEqual(self.build_calls, [HEAD])

    def test_stale_after_results(self):
        self.match_gate.clear()
        job = self.accepted()
        self.wait(job, lambda j: j['status'] == 'running')
        self.github.pr['head_sha'] = MOVED
        self.match_gate.set()
        self.assertEqual(self.sent(job)['status'], 'completed')
        self.assertIn('Stale comparison', self.body(job, 'final'))

    def test_changed_while_queued_never_builds_or_posts_start(self):
        self.build_gate.clear()
        first = self.accepted()
        self.wait(first, lambda j: j['comments']['start']['state'] == 'sent')
        second = self.accepted()
        self.github.pr['head_sha'] = MOVED
        self.build_gate.set()
        final = self.sent(second)
        self.assertEqual(final['status'], 'failed')
        self.assertEqual(final['comments']['start']['state'], 'skipped')
        self.assertIn('changed head while queued', final['error'])
        self.assertEqual(self.build_calls, [HEAD])
        self.assertNotIn(self.marker(second, 'start'), self.github.posts)

    def test_cancel_queued_and_failed_build_publish_final(self):
        self.build_gate.clear()
        active = self.accepted()
        self.wait(active, lambda j: j['comments']['start']['state'] == 'sent')
        queued = self.accepted()
        self.assertEqual(self.req('jobs/' + queued + '/cancel', {})[0], 200)
        final = self.sent(queued)
        self.assertEqual(final['status'], 'cancelled')
        self.assertEqual(final['comments']['start']['state'], 'skipped')
        self.assertIn('cancelled', self.body(queued, 'final').lower())
        self.fail_build = True
        self.build_gate.set()
        failed = self.sent(active)
        self.assertEqual(failed['status'], 'failed')
        self.assertIn('failed', self.body(active, 'final').lower())

    def test_terminal_outbox_retry_recovers_after_restart(self):
        self.github.lose_final_response = True
        job = self.accepted()
        self.wait(job, lambda j: j['comments']['final']['state'] == 'retry')
        self.stop()
        self.start()
        final = self.sent(job)
        self.assertEqual(final['status'], 'completed')
        self.assertEqual(final['comments']['final']['attempts'], 2)
        self.assertEqual(self.github.calls.count(self.marker(job, 'final')), 2)
        self.assertEqual(len(self.github.posts), 2)
        self.assertEqual(self.build_calls, [HEAD])


if __name__ == '__main__':
    unittest.main()
