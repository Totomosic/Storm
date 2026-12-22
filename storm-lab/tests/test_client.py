import importlib.util
import pathlib
import socket
import unittest
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('stormlab',pathlib.Path(__file__).resolve().parents[1]/'tools/stormlab.py')
client=importlib.util.module_from_spec(spec);spec.loader.exec_module(client)

class TailnetUrlTests(unittest.TestCase):
    @patch.object(client.socket,'getaddrinfo')
    def test_pin_verified_hostname_and_preserve_host(self,resolve):
        resolve.return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('100.115.247.124',8789)),(socket.AF_INET6,socket.SOCK_STREAM,6,'',('fd7a:115c:a1e0::1',8789,0,0))]
        self.assertEqual(client.service_url('http://example.ts.net:8789/'),('http://100.115.247.124:8789/','example.ts.net:8789'))
    @patch.object(client.socket,'getaddrinfo')
    def test_reject_mixed_public_addresses(self,resolve):
        resolve.return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('100.115.247.124',8789)),(socket.AF_INET,socket.SOCK_STREAM,6,'',('1.1.1.1',8789))]
        with self.assertRaises(ValueError):client.service_url('http://example.ts.net:8789/')
    def test_reject_public_http(self):
        with self.assertRaises(ValueError):client.service_url('http://example.com/')
        self.assertEqual(client.service_url('http://127.0.0.1:8788/'),('http://127.0.0.1:8788/',None))

class RequestTests(unittest.TestCase):
    def run_cli(self,args,response):
        import io,json
        from contextlib import redirect_stdout,redirect_stderr
        from unittest.mock import MagicMock
        opener=MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value=json.dumps(response).encode()
        with patch.object(client.sys,'argv',['stormlab','--url','http://localhost:8788/storm-lab/']+args), patch.object(client.pathlib.Path,'read_text',return_value='lab-test-token'), patch.object(client.urllib.request,'build_opener',return_value=opener), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            self.assertEqual(client.main(),0)
        req=opener.open.call_args.args[0]
        return req.full_url,req.data,json.loads(out.getvalue())
    def test_pull_list(self):
        body={'pulls':[],'comments_configured':False}
        url,post,output=self.run_cli(['pulls'],body)
        self.assertTrue(url.endswith('/storm-lab/api/v1/pulls'))
        self.assertIsNone(post)
        self.assertEqual(output,body)
    def test_commit_and_pr_submit(self):
        import json
        for args,selector in [
            (['run','abcdef0'],{'candidate':'abcdef0'}),
            (['run','--pr','7','--expected-head-sha','a'*40],{'pr_number':7,'expected_head_sha':'a'*40})
        ]:
            with self.subTest(args=args):
                url,post,output=self.run_cli(args,{'id':'a'*32})
                self.assertTrue(url.endswith('/storm-lab/api/v1/jobs'))
                self.assertEqual(json.loads(post),dict(**selector,suite='standard',times_ms=[100,500,1000],pairs=4,seed=42,max_plies=240))
    def test_reject_invalid_pr_arguments_before_request(self):
        import io
        from contextlib import redirect_stderr
        invalid=[['run','--pr','7'],['run','--pr','7','--expected-head-sha','abcd'],['run','--pr','0','--expected-head-sha','a'*40],['run','abcdef0','--pr','7','--expected-head-sha','a'*40],['run','abcdef0','--expected-head-sha','a'*40]]
        for args in invalid:
            with self.subTest(args=args), patch.object(client.sys,'argv',['stormlab']+args), patch.object(client.pathlib.Path,'read_text') as read, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as e:client.main()
                self.assertEqual(e.exception.code,2)
                read.assert_not_called()
