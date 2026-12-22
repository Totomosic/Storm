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
