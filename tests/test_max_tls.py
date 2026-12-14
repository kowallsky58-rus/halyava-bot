import hashlib
import os
import ssl
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, AsyncMock, MagicMock

from config import Config
from max_api import CA_FILES, MaxAPI, max_ssl_context


def config(**extra):
    env = dict(BOT_TOKEN="tg", CHANNEL_ID="-1001", ADMIN_ID="1", MAX_BOT_TOKEN="max")
    with patch.dict(os.environ, {**env, **extra}, clear=True), patch("config.load_dotenv"):
        return Config.load()


class TLS(unittest.IsolatedAsyncioTestCase):
    def test_defaults(self):
        conf = config()
        self.assertEqual(conf.max_api_base_url, "https://platform-api2.max.ru")
        self.assertTrue(conf.max_ssl_verify)
        tls = max_ssl_context()
        self.assertEqual(tls.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(tls.check_hostname)
        self.assertTrue(tls.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN)
        hashes = {hashlib.sha256(c).hexdigest() for c in tls.get_ca_certs(binary_form=True)}
        self.assertTrue(set(CA_FILES.values()) <= hashes)

    def test_missing_and_invalid(self):
        with TemporaryDirectory() as tmp, self.assertLogs(level="ERROR"):
            self.assertIs(max_ssl_context(directory=Path(tmp)), False)
            (Path(tmp) / next(iter(CA_FILES))).write_bytes(b"bad")
            self.assertIs(max_ssl_context(directory=Path(tmp)), False)
        self.assertEqual(ssl.create_default_context().verify_mode, ssl.CERT_REQUIRED)

    def test_explicit_disable(self):
        conf = config(MAX_SSL_VERIFY=" False ")
        with self.assertLogs(level="WARNING"):
            self.assertIs(max_ssl_context(conf.max_ssl_verify), False)
        with self.assertRaises(SystemExit):
            config(MAX_SSL_VERIFY="typo")

    async def test_url_override(self):
        with self.assertRaises(SystemExit):
            config(MAX_API_BASE_URL="http://example.org")
        client = MaxAPI(config(MAX_API_BASE_URL="https://example.org/proxy/"), None)
        client.session = MagicMock()
        response = client.session.request.return_value.__aenter__.return_value
        response.status = 200
        response.json = AsyncMock(return_value={})
        await client.request("GET", "/me")
        self.assertEqual(client.session.request.call_args.args, ("GET", "https://example.org/proxy/me"))

    async def test_session(self):
        client = MaxAPI(config(), None)
        client.poll = AsyncMock()
        client.outbox = AsyncMock()
        with patch("max_api.aiohttp.TCPConnector", wraps=__import__("aiohttp").TCPConnector) as connector:
            await client.run()
            self.assertIsInstance(connector.call_args.kwargs["ssl"], ssl.SSLContext)
            self.assertTrue(client.session.closed)
