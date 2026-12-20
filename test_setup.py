"""Exercise first install and enrollment without a live Zoom or ParaDev account."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge
import bridge_config as config
from pair import Pairing, pair


class SetupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(config, "CONFIG", Path(tmp.name)))
        self.addCleanup(os.umask, os.umask(0o077))
        self.data = json.loads(Path(__file__).with_name("settings.example.json").read_text())
        self.first = self.data["routes"][0]
        self.second = self.first | dict(id="00000000-0000-4000-8000-000000000004", name="Weekly")
        self.data["routes"].append(self.second)
        self.write_settings()

    def write_settings(self):
        (config.CONFIG / "settings.json").write_text(json.dumps(self.data))

    def mention(self, listener, channel, **changes):
        obj = dict(channel_id=channel, channel_name=listener.name, robot_jid="app@xmpp.zoom.us",
                   to_jid=channel + "@conference.xmpp.zoom.us", message="@app pair " + listener.code)
        payload = dict(account_id="account", operator_id="User", by_external_user=False, object=obj)
        payload.update(changes)
        return {"event": "team_chat.app_mention", "payload": payload}

    def enroll(self, route, channel):
        with patch("pair.HTTPServer") as factory, patch("builtins.print"):
            server = factory.return_value.__enter__.return_value
            server.handle_request.side_effect = lambda: server.zoom.receive(self.mention(server.zoom, channel), None)
            pair(route["id"])
            factory.assert_called_once_with(("127.0.0.1", self.data["port"]), bridge.Webhook)

    def test_first_install_and_new_channel(self):
        with patch("pair.sys.stdin", io.StringIO("client\nfake\napp@xmpp.zoom.us\nsecret\n")):
            self.enroll(self.first, "one")
        self.assertEqual((config.CONFIG / "pairing.json").stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(ValueError, "Pair all"):
            bridge.configuration()
        with patch("pair.first_credentials", side_effect=AssertionError):
            self.enroll(self.second, "two")
        settings, credentials = bridge.configuration()
        self.assertEqual(settings, self.data)
        self.assertEqual(credentials["channels"], {self.first["id"]: "one", self.second["id"]: "two"})
        with self.assertRaisesRegex(SystemExit, "Already paired"):
            pair(self.first["id"])
        self.assertEqual(config.pairing(), credentials)
        (config.CONFIG / "pairing.json").chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private file"):
            bridge.configuration()

    def test_enrollment_rejects_other_accounts_bots_operators_threads_and_reused_channels(self):
        credentials = dict(ZOOM_WEBHOOK_SECRET="secret", ZOOM_BOT_JID="app@xmpp.zoom.us",
                           ZOOM_OPERATOR_ID="User", ZOOM_ACCOUNT_ID="account", channels={"old": "one"})
        listener = Pairing(credentials, "Weekly")
        for event in (self.mention(listener, "one"), self.mention(listener, "two", operator_id="user"),
                      self.mention(listener, "two", account_id="other")):
            listener.receive(event, None)
            self.assertIsNone(listener.identity)
        for changes in (dict(reply_main_message_id="thread"), dict(robot_jid="other"),
                        dict(to_jid="wrong"), dict(channel_name="other")):
            event = self.mention(listener, "two")
            event["payload"]["object"].update(changes)
            listener.receive(event, None)
            self.assertIsNone(listener.identity)

    def test_rejects_invalid_settings_before_pairing(self):
        for changes in (dict(id=self.first["id"]), dict(name=self.first["name"].upper()),
                        dict(continued="false"), dict(timezone="Unknown/Zone"),
                        dict(workspace=""), dict(host=""), dict(id="../outside")):
            with self.subTest(changes=changes), patch.dict(self.second, changes):
                self.write_settings()
                with self.assertRaises(ValueError):
                    config.settings()
        self.data.update(port=0)
        self.write_settings()
        with self.assertRaises(ValueError):
            config.settings()
