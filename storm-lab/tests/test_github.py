import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import lab_github as g


def pr(**overrides):
    raw = {'number': 7, 'title': 'Fix search', 'state': 'open', 'draft': False,
           'head': {'sha': 'A' * 40, 'repo': {'full_name': g.REPO}},
           'base': {'ref': 'codex', 'sha': 'B' * 40,
                    'repo': {'full_name': g.REPO}},
           'html_url': 'https://not-github.example/token'}
    raw.update(overrides)
    return raw


class GitHubTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'token'
        self.api = g.GitHub(self.path)

    def token(self):
        self.path.write_text('fake-token-only-for-test\n')
        self.assertTrue(self.api.available())

    def test_anonymous_reads_and_own_repo_draft_support(self):
        self.assertFalse(self.api.available())
        with patch.object(self.api, '_request', return_value=([pr(draft=True)], '')) as req:
            self.assertEqual(self.api.list_open(), [{
                'number': 7, 'title': 'Fix search', 'state': 'open',
                'draft': True, 'supported': True, 'reason': None,
                'head_sha': 'a' * 40, 'head_repo': g.REPO,
                'base_ref': 'codex', 'base_sha': 'b' * 40,
                'url': f'https://github.com/{g.REPO}/pull/7',
            }])
            req.assert_called_once_with('GET', g.ROOT + '/pulls?state=open&per_page=100&page=1', None)

    def test_unsupported_prs(self):
        bad = [
            pr(head={'sha': 'a'*40, 'repo': None}),
            pr(head={'sha': 'a'*40, 'repo': {'full_name': 'fork/Storm'}}),
            pr(base={'sha': 'b'*40, 'ref': 'main', 'repo': {'full_name': g.REPO}}),
            pr(base={'sha': 'b'*40, 'ref': 'codex', 'repo': {'full_name': 'fork/Storm'}}),
            pr(head={'sha': 'aaa', 'repo': {'full_name': g.REPO}}),
            pr(state='closed'),
        ]
        for raw in bad:
            with self.subTest(raw=raw), patch.object(self.api, '_request', return_value=(raw, '')):
                normalized = self.api.get_pr(7)
                self.assertFalse(normalized['supported'])
                self.assertTrue(normalized['reason'])

    def test_invalid_pr_before_network_and_mismatched_response(self):
        for number in (True, 0, -4, '7', '1/other'):
            with self.subTest(number=number), patch.object(self.api, '_request') as req:
                with self.assertRaises(g.GitHubError) as cm:
                    self.api.get_pr(number)
                self.assertEqual(cm.exception.status, 400)
                req.assert_not_called()
        with patch.object(self.api, '_request', return_value=(pr(number=8), '')):
            with self.assertRaises(g.GitHubError) as cm:
                self.api.get_pr(7)
            self.assertEqual(cm.exception.status, 503)

    def test_token_required_for_comments(self):
        with patch.object(self.api, '_request') as req:
            with self.assertRaises(g.GitHubError):
                self.api.ensure_comment(7, '<!-- test -->', 'result')
            req.assert_not_called()

    def test_check_identity_is_read_only(self):
        with patch.object(self.api, '_request') as req:
            with self.assertRaises(g.GitHubError):
                self.api.check_identity()
            req.assert_not_called()
        self.token()
        with patch.object(self.api, '_request', return_value=({'id': 2}, '')) as req:
            self.assertEqual(self.api.check_identity(), 2)
            req.assert_called_once_with('GET', '/user', 'fake-token-only-for-test')

    def test_own_marker_and_pagination(self):
        self.token()
        marker = '<!-- marker -->'
        own = {'id': 33, 'user': {'id': 2}, 'body': marker}
        other = {'id': 11, 'user': {'id': 1}, 'body': marker}
        with patch.object(self.api, '_request', side_effect=[
                ({'id': 2}, ''),
                ([other], '<https://malicious.example>; rel="next"'),
                ([own], '')]) as req:
            self.assertEqual(self.api.ensure_comment(7, marker, 'result'), 33)
            self.assertEqual([c.args[0] for c in req.call_args_list], ['GET']*3)
            self.assertEqual(req.call_args_list[-1].args[1],
                             g.ROOT+'/issues/7/comments?per_page=100&page=2')

    def test_full_page_without_link_still_checked(self):
        self.token()
        marker = '<!-- marker -->'
        other = {'id': 11, 'user': {'id': 1}, 'body': marker}
        own = {'id': 33, 'user': {'id': 2}, 'body': marker}
        with patch.object(self.api, '_request', side_effect=[
                ({'id': 2}, ''), ([other] * 100, ''), ([own], '')]):
            self.assertEqual(self.api.ensure_comment(7, marker, 'result'), 33)

    def test_posts_after_absence_and_does_not_retry_ambiguous_write(self):
        self.token()
        marker = '<!-- marker -->'
        with patch.object(self.api, '_request', side_effect=[
                ({'id': 2}, ''), ([], ''), g.GitHubError('request failed'),
                ({'id': 2}, ''), ([{'id': 19, 'user': {'id': 2}, 'body': marker}], '')]) as req:
            with self.assertRaises(g.GitHubError):
                self.api.ensure_comment(7, marker, 'result')
            self.assertEqual(len(req.call_args_list), 3)
            self.assertEqual(self.api.ensure_comment(7, marker, 'result'), 19)
            posts = [call.args for call in req.call_args_list if call.args[0] == 'POST']
            self.assertEqual(len(posts), 1)
            self.assertEqual(posts[0][-1], {'body': 'result\n\n' + marker})

    def test_bad_identity_or_incomplete_lookup_refuses_to_post(self):
        self.token()
        for responses in [
            [({'login': 'test'}, '')],
            [({'id': 2}, ''), ({}, '')],
            [({'id': 2}, ''), ([], '<x>; rel="next"')],
        ]:
            with patch.object(g, 'MAX_PAGES', 1), patch.object(self.api, '_request', side_effect=responses) as req:
                with self.assertRaises(g.GitHubError):
                    self.api.ensure_comment(7, '<!-- marker -->', 'result')
                self.assertTrue(all(c.args[0] == 'GET' for c in req.call_args_list))

    def test_transport_fixed_https_header_timeout_and_no_redirect(self):
        self.token()
        with patch.object(g, 'HTTPSConnection') as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value
            response.status = 302
            response.getheader.return_value = 'https://malicious.example/'
            with self.assertRaises(g.GitHubError) as cm:
                self.api.get_pr(7)
            self.assertNotIn('fake-token', str(cm.exception))
            connect.assert_called_once_with('api.github.com', timeout=g.TIMEOUT)
            conn.request.assert_called_once()
            self.assertEqual(conn.request.call_args.args[:2], ('GET', g.ROOT + '/pulls/7'))
            self.assertEqual(conn.request.call_args.kwargs['headers']['Authorization'],
                             'Bearer fake-token-only-for-test')
            response.read.assert_not_called()
            conn.close.assert_called_once()

    def test_success_and_exception_do_not_expose_remote_details(self):
        with patch.object(g, 'HTTPSConnection') as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(pr()).encode()
            response.getheader.return_value = ''
            self.assertEqual(self.api.get_pr(7)['number'], 7)
            self.assertNotIn('Authorization', conn.request.call_args.kwargs['headers'])
            conn.request.side_effect = OSError('fake-token-only-for-test')
            with self.assertRaises(g.GitHubError) as cm:
                self.api.get_pr(7)
            self.assertNotIn('fake-token', str(cm.exception))


if __name__ == '__main__':
    unittest.main()
