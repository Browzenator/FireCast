"""Plex account tests. All HTTP is replaced with local fixtures."""
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

if __package__:
    from . import plex_link
else:
    import plex_link


class LinkTests(unittest.TestCase):
    def setUp(self):
        fake_https = patch.object(plex_link.http.client, "HTTPSConnection")
        self.addCleanup(fake_https.stop)
        self.https = fake_https.start()
        self.conn = self.https.return_value
        clock = patch.object(plex_link, "time")
        self.addCleanup(clock.stop)
        self.clock = clock.start().monotonic
        self.clock.return_value = 100
        self.link = plex_link.PlexLink()
        self.pin = dict(id=987654, code="mock_signin_code", expiresIn=300)

    def reply(self, data, status=200):
        res = Mock(status=status)
        res.read.return_value = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.conn.getresponse.return_value = res
        return res

    def signin(self):
        self.reply(self.pin, 201)
        self.link.start()
        self.reply(dict(self.pin, authToken="mock-account"))
        self.assertEqual(self.link.poll(), dict(connected=True, pending=False))

    def test_hosted_auth_poll_limit_and_disconnect(self):
        client = self.link.client_id
        self.assertNotEqual(client, plex_link.PlexLink().client_id)
        self.assertEqual(self.link.status(), dict(connected=False, pending=False))
        self.https.assert_not_called()
        self.reply(self.pin, 201)
        public = self.link.start()
        self.https.assert_called_once_with("plex.tv", timeout=7)
        self.assertEqual(self.conn.request.call_args.args, ("POST", "/api/v2/pins?strong=true"))
        headers = self.conn.request.call_args.kwargs["headers"]
        self.assertEqual(headers["X-Plex-Client-Identifier"], client)
        self.assertEqual(headers["X-Plex-Product"], "FireCast")
        self.assertNotIn("X-Plex-Token", headers)
        self.assertEqual(set(public), {"url", "code", "expires"})
        self.assertEqual(public["expires"], 300)
        self.assertNotIn(str(self.pin["id"]), str({**public, "url": ""}))
        uri = urlsplit(public["url"])
        self.assertEqual((uri.scheme, uri.netloc, uri.path, uri.query),
                         ("https", "app.plex.tv", "/auth", ""))
        self.assertEqual(parse_qs(uri.fragment.lstrip("?")), {
            "clientID": [client], "code": [public["code"]], "context[device][product]": ["FireCast"]})
        self.assertEqual(self.link.start(), public)
        self.reply(dict(self.pin, authToken=None))
        self.assertEqual(self.link.poll(), dict(connected=False, pending=True))
        self.assertEqual(self.conn.request.call_args.args, ("GET", "/api/v2/pins/987654"))
        self.reply(dict(self.pin, authToken="mock-account"))
        self.assertTrue(self.link.poll()["pending"])
        self.assertEqual(self.https.call_count, 2)
        self.clock.return_value += 1
        self.assertEqual(self.link.poll(), dict(connected=True, pending=False))
        self.assertEqual(self.link.token, "mock-account")
        self.assertNotIn("mock-account", repr(self.link))
        with self.assertRaises(RuntimeError):
            self.link.start()
        self.link.disconnect()
        self.assertNotEqual(self.link.client_id, client)
        self.assertEqual(self.link.token, "")
        self.assertFalse(self.link.poll()["connected"])
        self.assertEqual(self.https.call_count, 3)

    def test_poll_expiration_and_mismatched_pin(self):
        self.reply(self.pin)
        self.link.start()
        self.reply({"id": 44, "authToken": "wrong-pin"})
        with self.assertRaises(RuntimeError):
            self.link.poll()
        self.assertEqual(self.link.token, "")
        self.clock.return_value += 301
        self.assertEqual(self.link.poll(), dict(connected=False, pending=False))
        self.assertEqual(self.https.call_count, 2)
        self.reply(self.pin)
        self.link.start()
        self.reply({}, 404)
        self.assertFalse(self.link.poll()["pending"])

    def test_no_tokens_from_unrelated_servers_or_players(self):
        self.signin()
        records = [dict(clientIdentifier="other", provides="server", accessToken="other-account"),
                   dict(clientIdentifier="mine", provides="player", accessToken="player-account")]
        self.reply(records)
        with self.assertRaisesRegex(RuntimeError, "no access"):
            self.link.server_token("mine")
        self.reply(records + [dict(clientIdentifier="mine", provides="server,player",
                                   accessToken="mock-server", connections=[{"uri": "https://unused.invalid"}])])
        self.assertEqual(self.link.server_token("mine"), "mock-server")
        self.https.assert_called_with("clients.plex.tv", timeout=7)
        self.assertTrue(self.conn.request.call_args.args[1].startswith("/api/v2/resources?"))
        self.assertEqual(self.conn.request.call_args.kwargs["headers"]["X-Plex-Token"], "mock-account")
        self.assertEqual(self.link.server_token("mine"), "mock-server")
        self.assertEqual(self.https.call_count, 4)
        self.assertEqual(self.link.status(), dict(connected=True, pending=False))
        self.link.disconnect()
        with self.assertRaisesRegex(RuntimeError, "Sign in"):
            self.link.server_token("mine")

    def test_invalid_account_and_transient_errors(self):
        self.signin()
        self.reply({}, 503)
        with self.assertRaises(RuntimeError):
            self.link.server_token("mine")
        self.assertTrue(self.link.status()["connected"])
        self.reply({}, 401)
        with self.assertRaisesRegex(RuntimeError, "expired"):
            self.link.server_token("mine")
        self.assertFalse(self.link.status()["connected"])

    def test_untrusted_response_and_transport_errors(self):
        for status, data in [(302, b"private-data"), (200, b"private-data"),
                             (200, b"x" * 65537), (200, []), (200, dict(self.pin, id="../path")),
                             (200, dict(self.pin, code="private-data&u=https://example.invalid"))]:
            with self.subTest(status=status):
                response = self.reply(data, status)
                self.https.reset_mock()
                with self.assertRaises(RuntimeError) as exc:
                    self.link.start()
                self.assertNotIn("private-data", str(exc.exception))
                self.assertEqual(self.https.call_count, 1)
                self.conn.close.assert_called_once()
                if status == 200:
                    response.read.assert_called_once_with(65537)
                else:
                    response.read.assert_not_called()
        self.conn.request.side_effect = OSError("private-data")
        with self.assertRaises(RuntimeError) as exc:
            self.link.start()
        self.assertNotIn("private-data", str(exc.exception))

    def test_disconnect_cannot_be_undone_by_late_poll(self):
        self.reply(self.pin)
        self.link.start()
        response = self.reply(dict(self.pin, authToken="stale"))
        def cancel():
            self.link.disconnect()
            return response
        self.conn.getresponse.side_effect = cancel
        self.assertEqual(self.link.poll(), dict(connected=False, pending=False))
        self.assertEqual(self.link.token, "")


if __name__ == "__main__":
    unittest.main()
