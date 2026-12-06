import base64
from hashlib import sha256
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

from solving_mtg.upload_auth import browser_access_token


class BrowserAuthTest(unittest.TestCase):
    def test_loopback_pkce_and_refresh_without_saving_credentials(self):
        origin = "https://mtg.eigen.cl"
        callback_urls = []
        requests = []

        def server_json(actual_origin, path, body, **kwargs):
            self.assertEqual(actual_origin, origin)
            requests.append((path, body))
            if path == "/oauth/register":
                self.assertEqual(body["scope"], "library tournaments:manage")
                self.assertEqual(body["token_endpoint_auth_method"], "none")
                callback_urls.extend(body["redirect_uris"])
                return {"client_id": "public-test-client"}
            if body["grant_type"] == "authorization_code":
                expected = base64.urlsafe_b64encode(sha256(body["code_verifier"].encode()).digest()).decode().rstrip("=")
                self.assertEqual(query["code_challenge"], [expected])
                self.assertEqual(body["resource"], origin + "/mcp")
                self.assertEqual(body["code"], "c" * 43)
                return {"access_token": "test-access", "refresh_token": "test-refresh", "expires_in": 2,
                        "scope": "library tournaments:manage"}
            self.assertEqual(body["client_id"], "public-test-client")
            self.assertEqual(body["refresh_token"], "test-refresh")
            return {"access_token": "renewed-test", "refresh_token": "rotated-test", "expires_in": 900,
                    "scope": "library tournaments:manage"}

        def open_browser(url):
            nonlocal query
            parts = urlsplit(url)
            self.assertEqual(parts.path, "/oauth/authorize")
            query = parse_qs(parts.query)
            self.assertEqual(query["code_challenge_method"], ["S256"])
            self.assertEqual(query["redirect_uri"], callback_urls)
            parts = urlsplit(callback_urls[0])
            self.assertEqual(parts.hostname, "127.0.0.1")
            callback = callback_urls[0] + "?" + urlencode({"state": query["state"][0], "iss": origin, "code": "c" * 43})

            def visit():
                with urlopen(callback, timeout=2) as response:
                    self.assertEqual(response.status, 200)
                    self.assertNotIn(b"test-access", response.read())

            browser = Thread(target=visit)
            browser.start()
            browsers.append(browser)
            return True

        browsers = []
        query = {}
        with patch("solving_mtg.upload_auth._exchange", side_effect=server_json):
            auth = browser_access_token(origin, open_browser=open_browser, timeout=2)
            self.assertEqual(auth(), "renewed-test")
        for browser in browsers:
            browser.join()
        self.assertEqual([path for path, _ in requests], ["/oauth/register", "/oauth/token", "/oauth/token"])

    def test_missing_scopes_are_rejected(self):
        from solving_mtg.upload_auth import _Session
        with self.assertRaisesRegex(ValueError, "biblioteca"):
            _Session("https://mtg.eigen.cl", "x").set_token(
                {"scope": "library", "access_token": "a", "refresh_token": "r", "expires_in": 900})


if __name__ == "__main__":
    unittest.main()
