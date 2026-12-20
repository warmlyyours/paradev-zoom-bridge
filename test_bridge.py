import hashlib
import hmac
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import HTTPServer
from pathlib import Path
from unittest.mock import patch

import bridge
import bridge_config as config
from pair import Pairing, first_credentials
from zoom_chat import GENERAL, Webhook, Zoom, card_body

CONFIG = dict(ZOOM_CLIENT_ID="client", ZOOM_CLIENT_SECRET="fake", ZOOM_BOT_JID="bot@xmpp.zoom.us",
              ZOOM_WEBHOOK_SECRET="secret", ZOOM_ACCOUNT_ID="account", ZOOM_OPERATOR_ID="OwNeR",
              ZOOM_CHANNEL_ID="private")
HOST, WORKSPACE, CHAT_WORKSPACE, OWNER = "local", "reports", "chatspace", "user"
AUTOMATION = "00000000-0000-4000-8000-000000000003"
LINK = bridge.WORKSPACES + WORKSPACE
SETTINGS = dict(owner=OWNER, host=HOST, chat_workspace=CHAT_WORKSPACE)
ROUTE = dict(id=AUTOMATION, name="Daily checks", host=HOST, workspace=WORKSPACE, timezone="UTC", continued=False)


class CliTest(unittest.TestCase):
    def test_paradev_does_not_inherit_bot_secrets(self):
        with patch.dict(os.environ, CONFIG), patch("bridge.subprocess.run") as run:
            run.return_value.stdout = "[]"
            bridge.cli("automations", "logs")
            env = run.call_args.kwargs["env"]
            self.assertIn("PATH", env)
            self.assertFalse(CONFIG.keys() & env.keys())


class AutomationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(bridge, "STATE", Path(tmp.name)))
        self.enterContext(patch.dict(os.environ, CONFIG))
        self.zoom = Zoom("private", CONFIG)
        self.posts = []
        self.enterContext(patch("zoom_chat.post", side_effect=self.post))
        self.primary = bridge.Automation(self.zoom, ROUTE, SETTINGS)
        self.addCleanup(self.primary.db.close)
        self.enterContext(patch("bridge.cli", side_effect=self.cli))
        self.targets = []
        self.runs = [dict(id="one", hostId=HOST, v2WorkspaceId=WORKSPACE,
                          sessionKind="terminal", automationId=AUTOMATION, ownerUserId=OWNER,
                          status="dispatched", terminalSessionId="term1",
                          createdAt=datetime.now(timezone.utc).isoformat())]
        self.state = "idle"
        self.stamp = 10
        self.transcript = 'User: private\nAssistant: private\nZOOM {"status":"decision","text":"Check again?"}'
        self.event = {"event": "team_chat.app_mention", "payload": {
            "account_id": "account", "operator_id": "OwNeR", "by_external_user": False,
            "object": {"channel_id": "private", "message_id": "incoming",
                       "robot_jid": self.zoom.bot, "to_jid": self.zoom.jid,
                       "reply_main_message_id": "1", "message": "@bot compare prices"}}}

    def post(self, url, auth, body):
        if url.startswith("https://zoom.us/"):
            return {"access_token": "fake", "expires_in": 3600}
        self.posts.append(body)
        return {"message_id": f"api-{len(self.posts)}", "xmpp_message_id": str(len(self.posts))}

    def cli(self, *args):
        if args[:2] == ("workspaces", "get"):
            return dict(id=args[2], hostId=HOST, worktreePath="/report")
        if args[:2] == ("automations", "logs"):
            return self.runs
        terminal = args[args.index("--terminal") + 1]
        if args[:2] == ("agents", "explain"):
            return dict(terminalId=terminal, agentId="codex", state=self.state, lastEventAt=self.stamp)
        if args[:2] == ("agents", "read"):
            return dict(harness="codex", text=self.transcript)
        self.assertEqual(args[:2], ("terminals", "send"))
        self.assertNotIn("compare prices", str(args))
        self.targets.append(terminal)
        return {"status": "working"}

    def test_signed_http_round_trip(self):
        self.primary.poll()
        server = HTTPServer(("127.0.0.1", 0), Webhook)
        server.zoom, server.enqueue = self.zoom, self.primary.enqueue
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def send(event, secret=b"secret", age=0):
            raw = json.dumps(event).encode()
            stamp = str(int(time.time()) - age)
            sig = hmac.digest(secret, b"v0:" + stamp.encode() + b":" + raw, "sha256").hex()
            req = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/zoom", raw,
                                         {"x-zm-request-timestamp": stamp, "x-zm-signature": "v0=" + sig})
            with urllib.request.urlopen(req, timeout=2) as response:
                return json.load(response)

        result = send({"event": "endpoint.url_validation", "payload": {"plainToken": "test"}})
        self.assertEqual(result["encryptedToken"], hmac.new(b"secret", b"test", hashlib.sha256).hexdigest())
        for args in [(b"wrong", 0), (b"secret", 500)]:
            with self.assertRaises(urllib.error.HTTPError) as err:
                send(self.event, *args)
            err.exception.close()
            self.assertEqual(err.exception.code, 401)
        send(self.event)
        send(self.event)
        self.primary.tick()
        self.primary.tick()
        self.assertEqual(self.targets, ["term1"])
        self.assertIn("owner@xmpp.zoom.us", self.posts[0]["content"]["head"]["text"])
        self.assertIn("Select this app", str(self.posts[0]))
        self.assertIn("Received", self.posts[1]["content"]["head"]["text"])
        self.assertEqual(self.posts[1]["reply_to"], "1")
        self.assertNotIn("User: private", str(self.posts))
        self.stamp += 1
        answer = "\n".join(f"Ticket {i} is ready for review." for i in range(24))
        self.transcript = "Assistant: ZOOM " + json.dumps(dict(status="ok", text=answer))
        self.assertEqual(bridge.summary(dict(terminal="term1", host=HOST, workspace=WORKSPACE))[0], "attention")
        self.primary.poll()
        self.primary.poll()
        self.assertEqual(len(self.posts), 3)
        self.assertEqual(self.posts[2]["reply_to"], "1")
        body = self.posts[2]["content"]["body"]
        self.assertIn(answer, "\n".join(item.get("text", "") for item in body))

    def test_card_sections_and_named_links(self):
        body = card_body("Two tickets open.\n# Your decision\n- Confirm price\n- Check tax\n" + LINK, False)
        self.assertTrue(body[1]["style"]["bold"])
        self.assertEqual(body[2]["text"], "• Confirm price\n• Check tax")
        self.assertEqual((body[3]["link"], body[3]["text"]), (LINK, "Open ParaDev"))
        self.assertEqual(card_body("# Needs attention", True)[0]["text"], "*Needs attention*")

    def test_decision_card_uses_markdown_links_with_owner_mention(self):
        report = "https://app.basecamp.com/123/buckets/456/messages/789"
        self.transcript = "Assistant: ZOOM " + json.dumps(dict(status="decision", text="Choose?", report=report))
        self.primary.poll()
        card = self.posts[0]
        self.assertTrue(card["is_markdown_support"])
        self.assertIn("owner@xmpp.zoom.us", card["content"]["head"]["text"])
        body = card["content"]["body"]
        self.assertFalse(any("link" in item for item in body))
        self.assertIn("Full Basecamp report <" + report + ">", str(body))
        self.assertIn("Open ParaDev <" + LINK + ">", str(body))
        self.assertEqual(body[-1]["type"], "actions")

    def start_chat(self):
        self.primary.db.execute("""INSERT INTO runs(id, terminal, channel, root, host, workspace, last_event)
            VALUES (?, 'chat', 'private', ?, ?, ?, '10')""", (GENERAL, GENERAL, HOST, CHAT_WORKSPACE))

    def test_general_mentions_continue_separately_with_no_cross_posting(self):
        self.primary.poll()
        self.start_chat()
        self.transcript = 'Assistant: ZOOM {"status":"ok","text":"Ready."}'
        obj = self.event["payload"]["object"]
        with patch.dict(obj, message_id="main", reply_main_message_id=None):
            self.zoom.receive(self.event, self.primary.enqueue)
            self.zoom.receive(self.event, self.primary.enqueue)
        self.primary.tick()
        self.assertEqual(self.targets, ["chat"])
        self.assertNotIn("reply_to", self.posts[-1])
        self.stamp = 11
        self.primary.watch(self.primary.db.execute("SELECT * FROM runs WHERE id=?", (GENERAL,)).fetchone())
        self.assertNotIn("reply_to", self.posts[-1])
        with patch.dict(obj, message_id="more", reply_main_message_id="3"):
            self.zoom.receive(self.event, self.primary.enqueue)
        other = bridge.Automation(self.zoom, ROUTE, SETTINGS)
        self.addCleanup(other.db.close)
        other.tick()
        self.assertEqual(self.posts[-1]["reply_to"], "3")
        self.stamp = 12
        other.watch(other.db.execute("SELECT * FROM runs WHERE id=?", (GENERAL,)).fetchone())
        self.assertEqual(self.posts[-1]["reply_to"], "3")
        self.stamp = 10
        self.zoom.receive(self.event, other.enqueue)
        other.tick()
        self.assertEqual(self.targets, ["chat", "chat", "term1"])
        self.assertEqual(self.posts[-1]["reply_to"], "1")

    def test_failed_receipt_never_resends_agent_request(self):
        self.primary.poll()
        self.zoom.receive(self.event, self.primary.enqueue)
        with patch.object(self.zoom, "send", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            self.primary.tick()
        self.primary.tick()
        self.stamp += 1
        self.primary.poll()
        self.assertEqual(self.targets, ["term1"])
        self.assertEqual(self.posts[-1]["reply_to"], "1")

    def test_identity_thread_and_channel(self):
        self.primary.poll()
        p = self.event["payload"]
        for obj, key, wrong in [(p, "operator_id", "owner"), (p, "account_id", "other"),
                                (p["object"], "robot_jid", "wrong"), (p["object"], "to_jid", "wrong"),
                                (p, "by_external_user", True), (p["object"], "channel_id", "public"),
                                (p["object"], "reply_main_message_id", "unknown")]:
            with patch.dict(obj, {key: wrong}):
                self.zoom.receive(self.event, self.primary.enqueue)
        self.primary.tick()
        self.assertEqual(self.targets, [])

    def test_old_thread_survives_restart_and_both_runs_use_same_workspace(self):
        self.primary.poll()
        self.runs.insert(0, dict(self.runs[0], id="two", terminalSessionId="term2"))
        self.primary.poll()
        self.zoom.receive(self.event, self.primary.enqueue)
        other = bridge.Automation(self.zoom, ROUTE, SETTINGS)
        self.addCleanup(other.db.close)
        other.tick()
        self.assertEqual(self.targets, ["term1"])

    def test_busy_then_gone(self):
        self.primary.poll()
        self.zoom.receive(self.event, self.primary.enqueue)
        self.state = "working"
        self.primary.tick()
        self.assertEqual(len(self.posts), 1)
        self.state = "exited"
        self.primary.tick()
        self.assertEqual(self.targets, [])
        self.assertIn("unavailable", str(self.posts[-1]))

    def test_missed_and_unknown_targets_never_receive_input(self):
        self.runs[0].update(status="missed")
        self.runs.append(dict(self.runs[0], id="two", status="dispatched", hostId="wrong"))
        self.primary.poll()
        self.primary.poll()
        self.zoom.receive(self.event, self.primary.enqueue)
        self.primary.tick()
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.targets, [])

    def test_button_is_allowlisted_and_once_only(self):
        self.primary.poll()
        self.stamp += 1
        self.primary.poll()
        event = {"event": "interactive_message_actions", "payload": {
            "accountId": self.zoom.account, "userId": self.zoom.owner, "robotJid": self.zoom.bot,
            "toJid": self.zoom.jid, "messageId": "api-2", "actionItem": {"value": "check"}}}
        for action in ("delete", "check", "check"):
            event["payload"]["actionItem"]["value"] = action
            self.zoom.receive(event, self.primary.enqueue)
        self.primary.tick()
        self.assertEqual(self.targets, ["term1"])
        self.assertIn("Read only", next(self.primary.folder.glob("*.txt")).read_text())

    def test_pairing_requires_private_code_and_internal_operator(self):
        receiver = Pairing(CONFIG | {"channels": {}}, ROUTE["name"])
        payload = self.event["payload"]
        payload["object"].update(type="to_channel", channel_name="ParaDev · Daily checks", reply_main_message_id=None)
        receiver.receive(self.event, None)
        self.assertIsNone(receiver.identity)
        payload["object"]["message"] = "@bot pair " + receiver.code
        with patch.dict(payload, by_external_user=True):
            receiver.receive(self.event, None)
            self.assertIsNone(receiver.identity)
        receiver.receive(self.event, None)
        self.assertEqual(receiver.identity, ("account", "private", "OwNeR"))

    def test_signed_channel_shape_without_type(self):
        receiver = Pairing(CONFIG | {"channels": {}}, ROUTE["name"])
        obj = self.event["payload"]["object"]
        obj.update(message="@bot pair " + receiver.code, channel_name="ParaDev · Daily checks",
                   channel_owner_account_id="account", reply_main_message_id=None)
        for wrong in (dict(type="to_contact"), dict(channel_name="other"), dict(channel_id=""),
                      dict(channel_owner_account_id="other")):
            with patch.dict(obj, wrong):
                receiver.receive(self.event, None)
                self.assertIsNone(receiver.identity)
        receiver.receive(self.event, None)
        self.assertEqual(receiver.identity, ("account", "private", "OwNeR"))

    def test_incomplete_piped_credentials_fail_closed(self):
        with patch("pair.sys.stdin", io.StringIO("client\n")):
            with self.assertRaisesRegex(SystemExit, "Invalid credential"):
                first_credentials()


    def test_interrupted_send_is_not_replayed(self):
        self.primary.poll()
        self.zoom.receive(self.event, self.primary.enqueue)
        self.primary.db.execute("UPDATE inbox SET status='sending'")
        other = bridge.Automation(self.zoom, ROUTE, SETTINGS)
        self.addCleanup(other.db.close)
        other.tick()
        self.assertEqual(self.targets, [])
        self.assertIn("uncertain", str(self.posts[-1]))

    def test_blocked_permission_prompt_and_expired_job(self):
        self.primary.poll()
        self.state = "blocked"
        self.stamp += 1
        self.primary.poll()
        self.zoom.receive(self.event, self.primary.enqueue)
        self.primary.tick()
        self.assertIn("direct input", str(self.posts[-1]))
        self.state = "idle"
        self.event["payload"]["object"]["message_id"] = "other"
        self.zoom.receive(self.event, self.primary.enqueue)
        self.primary.db.execute("UPDATE inbox SET created=0 WHERE status='queued'")
        self.primary.tick()
        self.assertIn("expired", str(self.posts[-1]))
        self.assertEqual(self.targets, [])

    def test_basecamp_link_and_no_historical_backfill(self):
        self.runs.insert(0, dict(self.runs[0], id="old", createdAt="2020-01-01T00:00:00Z"))
        link = "https://app.basecamp.com/123/buckets/456/messages/789"
        self.transcript = 'Assistant: ZOOM ' + json.dumps(dict(status="ok", text="Done", report=link))
        self.primary.poll()
        self.assertEqual(len(self.posts), 1)
        self.assertIn(link, str(self.posts[0]))
        self.assertNotIn("owner@xmpp.zoom.us", str(self.posts[0]))

    def test_transcript_privacy(self):
        for invalid in ("Assistant: confidential", "Assistant: ZOOM {broken}",
                        'User: ZOOM {"status":"ok","text":"confidential"}',
                        'Assistant: ZOOM {"status":"ok","text":"https://example.org/confidential"}'):
            self.transcript = invalid
            self.assertNotIn("confidential", bridge.summary(dict(terminal="term1", host=HOST, workspace=WORKSPACE))[1])
            self.assertNotIn("confidential", bridge.summary(dict(terminal="term1", host=HOST, workspace=WORKSPACE), follow_up=True)[1])
        for text in ("x" * 2001, "Ticket\nBearer\nsecret", "Ticket\n/home/user/private", "Ticket\rhidden"):
            self.transcript = "Assistant: ZOOM " + json.dumps(dict(status="ok", text=text))
            self.assertEqual(bridge.summary(dict(terminal="term1", host=HOST, workspace=WORKSPACE), follow_up=True)[0], "attention")

    def another(self, **kwargs):
        route = dict(id="00000000-0000-0000-0000-000000000001", host=HOST, name="Other",
                     workspace=None, timezone="Europe/Madrid", continued=False)
        automation = bridge.Automation(Zoom("other", CONFIG), route | kwargs, SETTINGS)
        self.addCleanup(automation.db.close)
        return automation

    def test_separate_automation_databases_and_dynamic_workspace(self):
        other = self.another()
        channels = bridge.Channels([self.primary, other])
        with self.assertRaises(ValueError):
            bridge.Channels([self.primary, self.primary])
        self.primary.poll()
        self.runs[0].update(automationId=other.id, v2WorkspaceId="fresh", terminalSessionId="job")
        other.poll()
        self.assertIn("workspaces/fresh", str(self.posts[-1]))
        self.assertEqual(self.posts[-1]["to_jid"], other.zoom.jid)
        with patch.dict(self.event["payload"]["object"], channel_id="other", to_jid=other.zoom.jid):
            channels.receive(self.event, None)
            with patch.dict(self.event["payload"]["object"], reply_main_message_id="2"):
                with patch.dict(self.event["payload"], operator_id="stranger"):
                    channels.receive(self.event, None)
                self.assertEqual(other.db.execute("SELECT count(*) FROM inbox").fetchone()[0], 0)
                channels.receive(self.event, None)
        self.runs.insert(0, dict(self.runs[0], id="next", v2WorkspaceId="fresh2", terminalSessionId="job2"))
        other.poll()
        other.tick()
        self.primary.tick()
        self.assertEqual(self.targets, ["job"])
        self.assertEqual(self.posts[-1]["reply_to"], "2")
        self.assertEqual(self.posts[-1]["to_jid"], other.zoom.jid)
        self.assertTrue(list(other.folder.glob("*.txt")))
        self.assertFalse(list(self.primary.folder.glob("*.txt")))

    def test_general_launch_on_demand_and_marker_check(self):
        other = self.another()
        other.enqueue(GENERAL, "test", "Question")
        with patch("bridge.cli", return_value=dict(terminalId="general")) as cli:
            other.tick()
            self.assertIn("--sandbox read-only --ask-for-approval never", cli.call_args.args[-1])
            self.assertIn(CHAT_WORKSPACE, cli.call_args.args)
        other.tick()
        self.assertFalse(self.targets)
        self.transcript = "Assistant: PARADEV_CHANNEL_READY"
        other.tick()
        other.tick()
        self.assertEqual(self.targets, ["general"])
        self.stamp += 1
        self.transcript = 'Assistant: ZOOM {"status":"ok","text":"First response"}'
        other.poll(False)
        self.assertIn("First response", str(self.posts[-1]))
        other.enqueue(GENERAL, "next", "More")
        other.tick()
        self.assertEqual(self.targets, ["general", "general"])

    def test_reused_terminal_never_accepts_an_old_thread(self):
        other = self.another(continued=True)
        self.stamp = int(time.time()*1000) + 3000
        self.runs[0].update(automationId=other.id)
        other.poll()
        other.enqueue("1", "test", "Question")
        self.runs.insert(0, dict(self.runs[0], id="new", createdAt=datetime.fromtimestamp(
            time.time()+1, timezone.utc).isoformat()))
        self.stamp += 1
        other.tick()
        self.assertFalse(self.targets)
        self.assertIn("newer run", str(self.posts[-1]))
        other.poll()
        self.assertNotIn("reply_to", self.posts[-1])
        self.assertEqual(len(self.posts), 3)

    def test_reject_other_owner_and_ignore_stale_turn_on_reuse(self):
        other = self.another(continued=True)
        self.runs[0].update(automationId=other.id, ownerUserId="wrong")
        other.poll()
        self.assertFalse(other.db.execute("SELECT 1 FROM runs").fetchone())
        self.runs[0].update(ownerUserId=OWNER)
        other.poll()
        self.assertFalse(self.posts)

    def test_optional_last_basecamp_link_only(self):
        self.transcript += "\nhttps://app.basecamp.com/123/buckets/456/messages/789"
        self.primary.poll()
        self.assertIn("Check again?", str(self.posts[-1]))
        self.transcript += "/other"
        self.stamp += 1
        self.primary.poll()
        self.assertNotIn("Check again?", str(self.posts[-1]))

    def test_button_routes_to_its_own_channel(self):
        other = self.another()
        self.runs[0].update(automationId=other.id, terminalSessionId="another")
        other.poll()
        bridge.Channels([self.primary, other]).receive({"event": "interactive_message_actions", "payload": {
            "accountId": self.zoom.account, "userId": self.zoom.owner, "robotJid": self.zoom.bot,
            "toJid": other.zoom.jid, "messageId": "api-1", "actionItem": {"value": "check"}}}, None)
        self.primary.tick()
        other.tick()
        self.assertEqual(self.targets, ["another"])

    def test_remote_run_never_receives_a_local_path_or_raw_input(self):
        other = self.another(host="mac", workspace="ws")
        self.runs[0].update(automationId=other.id, hostId="mac", v2WorkspaceId="ws")
        other.poll()
        other.enqueue("1", "test", "compare prices")
        other.tick()
        self.assertEqual(self.targets, ["term1"])
        self.assertFalse(list(other.folder.glob("*.txt")))

    def test_unlisted_pinned_workspace_general_chat_uses_bridge_workspace(self):
        other = self.another(workspace="missing")
        other.enqueue(GENERAL, "test", "Question")
        with patch("bridge.cli", return_value=dict(terminalId="chat")) as cli:
            other.tick()
            self.assertIn(CHAT_WORKSPACE, cli.call_args.args)
        run = other.db.execute("SELECT * FROM runs WHERE id=?", (GENERAL,)).fetchone()
        self.assertEqual(run["workspace"], CHAT_WORKSPACE)
        self.assertEqual(other.workspace, "missing")

    def test_existing_state_rejects_different_channel(self):
        self.primary.poll()
        with self.assertRaisesRegex(ValueError, "channel binding"):
            bridge.Automation(Zoom("changed", CONFIG), ROUTE, SETTINGS)

    def test_channel_evidence_is_privately_scoped(self):
        self.primary.poll()
        other = self.another()
        self.assertEqual(json.loads(other.general_question("other"))["recent"], [])
        context = json.loads(self.primary.general_question("here"))
        self.assertEqual(context["report_workspace"], "/report")
        self.assertEqual(context["recent"][0]["outcome"], "Check again?")
        self.assertNotIn("private", str(context))

    def test_remote_channel_general_session_runs_on_bridge_host(self):
        other = self.another(host="mac", workspace="remote")
        other.enqueue(GENERAL, "first", "Summary")
        with patch("bridge.cli", return_value=dict(terminalId="chat")) as cli:
            other.tick()
            self.assertIn(HOST, cli.call_args.args)
            self.assertIn(CHAT_WORKSPACE, cli.call_args.args)
            self.assertIn("--sandbox read-only", cli.call_args.args[-1])

    def test_closed_general_session_resumes_only_an_exact_saved_match(self):
        self.transcript = "User: Private read-only conversation about Daily checks (" + AUTOMATION + "). Setup\nAssistant: PARADEV_CHANNEL_READY"
        self.start_chat()
        row = self.primary.db.execute("SELECT * FROM runs WHERE id=?", (GENERAL,)).fetchone()
        home = bridge.STATE
        (home/".codex").mkdir()
        with bridge.closing(bridge.sqlite3.connect(home/".codex/state_5.sqlite", isolation_level=None)) as db:
            db.execute("CREATE TABLE threads (id, first_user_message, archived, approval_mode)")
            with patch("bridge.Path.home", return_value=home), patch("bridge.cli") as cli:
                cli.return_value = dict(harness="codex", text=self.transcript, terminalId="new")
                self.assertFalse(self.primary.resume_general(row))
                db.execute("INSERT INTO threads VALUES (?, ?, 0, 'never')",
                           (AUTOMATION, "Private read-only conversation about Daily checks (" + AUTOMATION + "). Setup"))
                self.assertTrue(self.primary.resume_general(row))
                self.assertIn("resume --sandbox read-only --ask-for-approval never " + AUTOMATION,
                              cli.call_args.args[-1])
                db.execute("INSERT INTO threads SELECT * FROM threads")
                self.assertFalse(self.primary.resume_general(row))
                self.assertFalse(self.primary.resume_general({"id": "dated"}))
        run = self.primary.db.execute("SELECT * FROM runs WHERE id=?", (GENERAL,)).fetchone()
        self.assertEqual(run["terminal"], "new")
        self.assertIsNone(run["last_event"])

    def test_continued_session_compaction_does_not_create_another_alert(self):
        other = self.another(continued=True)
        self.runs[0].update(automationId=other.id)
        self.stamp = int(time.time()*1000) + 10000
        other.poll()
        self.transcript = "Assistant: Context compacted"
        self.stamp += 1
        other.poll()
        other.enqueue("1", "follow-up", "Explain")
        other.tick()
        other.tick()
        self.assertEqual(self.targets, ["term1"])
        self.assertEqual(len(self.posts), 2)
        self.assertIn("Received", str(self.posts[-1]))
