"""Zoom Team Chat, one admin-managed bot and separate private channels."""
import base64
import hashlib
import hmac
import json
import re
import time
import urllib.request
from http.server import BaseHTTPRequestHandler


GENERAL = "@channel"
ACTIONS = {
    "explain": "Explain the evidence and next step. Read only. Do not make changes.",
    "check": "Recheck the current state and report the result. Read only. Do not make changes.",
}


def card_body(text, alert):
    body = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        item = {"type": "message", "text": line}
        if line.startswith(("https://app.paradev.com/workspaces/", "https://app.basecamp.com/")):
            label = "Open ParaDev" if line.startswith("https://app.paradev.com/") else "Full Basecamp report"
            # Zoom rejects native links on Markdown cards, which are required for @mentions.
            if alert:
                item["text"] = f"{label} <{line}>"
            else:
                item.update(text=label, link=line)
        elif line.startswith("# "):
            # Zoom ignores native styles when Markdown is enabled for an alert mention.
            if alert:
                item["text"] = "*" + line[2:] + "*"
            else:
                item.update(text=line[2:], style={"bold": True})
        elif line.startswith(("- ", "• ")):
            item["text"] = "• " + line[2:]
            if body and body[-1]["text"].startswith("• "):
                body[-1]["text"] += "\n" + item["text"]
                continue
        body.append(item)
    return body


def post(url, auth, body):
    request = urllib.request.Request(url, json.dumps(body).encode() if body else b"", {
        "Authorization": auth,
        "Content-Type": "application/json" if body else "application/x-www-form-urlencoded",
    })
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.load(response)


class Receiver:
    def __init__(self, secret):
        self.secret = secret.encode()

    def verify(self, timestamp, signature, raw):
        if not re.fullmatch(r"[0-9]{10}", timestamp) or abs(time.time() - int(timestamp)) > 300:
            return False
        digest = hmac.digest(self.secret, b"v0:" + timestamp.encode() + b":" + raw, "sha256")
        return signature.isascii() and hmac.compare_digest("v0=" + digest.hex(), signature)

    def receive(self, event, enqueue):
        if event["event"] == "endpoint.url_validation":
            token = event["payload"]["plainToken"]
            return {"plainToken": token, "encryptedToken": hmac.digest(self.secret, token.encode(), "sha256").hex()}
        self.handle(event, enqueue)


class Zoom(Receiver):
    def __init__(self, channel, config):
        super().__init__(config["ZOOM_WEBHOOK_SECRET"])
        self.account = config["ZOOM_ACCOUNT_ID"]
        self.bot = config["ZOOM_BOT_JID"]
        self.channel = channel
        self.owner = config["ZOOM_OPERATOR_ID"]
        credentials = config["ZOOM_CLIENT_ID"] + ":" + config["ZOOM_CLIENT_SECRET"]
        if not all((self.secret, self.account, self.bot, self.channel, self.owner,
                    config["ZOOM_CLIENT_ID"], config["ZOOM_CLIENT_SECRET"])):
            raise ValueError("Missing Zoom configuration")
        self.basic = "Basic " + base64.b64encode(credentials.encode()).decode()
        self.expires = 0

    @property
    def jid(self):
        return self.channel + "@conference.xmpp.zoom.us"

    def send(self, title, text, *, parent=None, alert=False, buttons=False):
        if time.monotonic() >= self.expires:
            token = post("https://zoom.us/oauth/token?grant_type=client_credentials", self.basic, None)
            self.auth = "Bearer " + token["access_token"]
            self.expires = time.monotonic() + int(token["expires_in"]) - 90
        if alert:
            title = f"<!{self.owner.lower()}@xmpp.zoom.us|Operator> " + title
        body = card_body(text, alert)
        if buttons:
            body.append({"type": "actions", "items": [
                {"text": "Explain", "value": "explain", "style": "Default"},
                {"text": "Recheck", "value": "check", "style": "Primary"},
            ]})
        data = {"robot_jid": self.bot, "to_jid": self.jid, "account_id": self.account,
                "is_markdown_support": alert, "content": {"head": {"text": title}, "body": body}}
        if parent:
            data["reply_to"] = parent
        result = post("https://api.zoom.us/v2/im/chat/messages", self.auth, data)
        # Thread replies use the XMPP ID. Button events can refer to the API ID.
        return result.get("xmpp_message_id") or result["message_id"], result["message_id"]

    def handle(self, event, enqueue):
        p = event["payload"]
        if event["event"] == "team_chat.app_mention":
            obj = p["object"]
            if (p["account_id"] != self.account or p["operator_id"] != self.owner
                    or p.get("by_external_user") is not False or obj["channel_id"] != self.channel
                    or obj.get("channel_owner_account_id", self.account) != self.account
                    or obj["robot_jid"] != self.bot or obj["to_jid"] != self.jid):
                return
            root = obj.get("reply_main_message_id") or GENERAL
            key = "mention:" + obj["message_id"]
            message = obj["message"].strip()
        elif event["event"] == "interactive_message_actions":
            if (p["accountId"] != self.account or p["userId"] != self.owner
                    or p["robotJid"] != self.bot or p["toJid"] != self.jid):
                return
            root = p.get("replyMainMessageId") or p["messageId"]
            action = p["actionItem"]["value"]
            message = ACTIONS.get(action)
            key = "action:" + p["messageId"] + ":" + action
        else:
            return
        if root and message and len(message) <= 3000:
            enqueue(root, hashlib.sha256(key.encode()).hexdigest(), message)


class Webhook(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Keep URL parameters and chat content out of journal logs.

    def do_POST(self):
        if self.path != "/zoom":
            return self.send_error(404)
        self.connection.settimeout(4)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 65536 or self.headers.get("Transfer-Encoding"):
                return self.send_error(400)
            raw = self.rfile.read(size)
            zoom = self.server.zoom
            if not zoom.verify(self.headers.get("x-zm-request-timestamp", ""),
                               self.headers.get("x-zm-signature", ""), raw):
                return self.send_error(401)
            response = zoom.receive(json.loads(raw), self.server.enqueue)
        except (ValueError, KeyError, AttributeError, TypeError, RecursionError, TimeoutError):
            return self.send_error(400)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response or {}).encode())
