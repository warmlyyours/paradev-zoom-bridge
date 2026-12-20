"""Enroll one configured automation from a signed, operator-only channel mention."""
import argparse
import getpass
import os
import secrets
import sys
import time
from http.server import HTTPServer

import bridge_config as config
from zoom_chat import Receiver, Webhook


class Pairing(Receiver):
    def __init__(self, credentials, name):
        super().__init__(credentials["ZOOM_WEBHOOK_SECRET"])
        self.credentials = credentials
        self.name = "ParaDev · " + name
        self.code = secrets.token_hex(12)
        self.identity = None

    def handle(self, event, enqueue):
        p = event["payload"]
        if event["event"] != "team_chat.app_mention" or p.get("by_external_user") is not False:
            return
        obj = p["object"]
        account, channel, operator = p["account_id"], obj["channel_id"], p["operator_id"]
        if (not all(config.identifier(s) for s in (account, channel, operator))
                or obj.get("type", "to_channel") != "to_channel" or obj.get("reply_main_message_id")
                or obj["channel_name"] != self.name or obj["robot_jid"] != self.credentials["ZOOM_BOT_JID"]
                or obj["to_jid"] != channel + "@conference.xmpp.zoom.us"
                or obj.get("channel_owner_account_id", account) != account
                or self.credentials.get("ZOOM_ACCOUNT_ID", account) != account
                or self.credentials.get("ZOOM_OPERATOR_ID", operator) != operator
                or channel in self.credentials["channels"].values()):
            return
        if obj["message"].rstrip().endswith("pair " + self.code):
            self.identity = account, channel, operator


def first_credentials():
    values = {"channels": {}}
    for key in config.CREDENTIALS:
        value = (getpass.getpass(key + " (hidden) ") if sys.stdin.isatty() else sys.stdin.readline()).strip()
        if not value or not value.isprintable():
            raise SystemExit("Invalid credential. Nothing saved.")
        values[key] = value
    return values


def pair(automation):
    os.umask(0o077)
    settings = config.settings()
    routes = {r["id"]: r for r in settings["routes"]}
    if automation not in routes:
        raise SystemExit("Automation missing from settings.json")
    credentials = config.pairing() or first_credentials()
    if automation in credentials["channels"]:
        raise SystemExit("Already paired. Refusing to replace an existing binding.")
    listener = Pairing(credentials, routes[automation]["name"])
    with HTTPServer(("127.0.0.1", settings["port"]), Webhook) as server:
        server.zoom, server.enqueue, server.timeout = listener, None, 1
        print("Validate the endpoint at /zoom. Confirm this channel is private:", listener.name)
        print("Select the bot mention there within ten minutes, followed by: pair", listener.code, flush=True)
        expires = time.monotonic() + 600
        while not listener.identity:
            if time.monotonic() >= expires:
                raise SystemExit("Pairing expired. Nothing saved.")
            server.handle_request()
    account, channel, operator = listener.identity
    credentials.update(ZOOM_ACCOUNT_ID=account, ZOOM_OPERATOR_ID=operator)
    credentials["channels"][automation] = channel
    config.save_pairing(credentials)
    print("Paired. Start the bridge after enrolling all configured channels.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("automation", help="Automation UUID from settings.json")
    pair(parser.parse_args().automation)
