# Zoom Team Chat bridge for Paradev

Get a private Zoom card when a scheduled [Paradev](https://github.com/ParadevAI/Paradev)
automation finishes or needs help. Reply in the card's thread to continue
that run, or ask a question in the main channel for a read-only look at recent
results. Each automation gets its own channel.

This is an independent, self-hosted integration for **one trusted operator**
using Codex terminal sessions. It uses the Paradev CLI, Zoom's chatbot API,
Python's standard library and local SQLite files. No change to Paradev is required.

## What a conversation looks like

> **Daily checks · 12 May 08:30 · Decision needed**<br>
> Two checks failed.<br>
> **Next step**<br>
> • Should I retry the failed checks?<br>
> Open ParaDev · Explain · Recheck

| In Zoom | What happens |
| --- | --- |
| Select the app from the `@` picker in the channel and ask “What changed this week?” | A dedicated read-only Codex conversation gets up to five summaries for this automation and its verified local report folder when available. |
| Reply on the dated card with the selected mention and “Which checks failed?” | The question goes to the original run. **Received** confirms delivery to the agent. The answer follows in the thread. |
| Press **Explain** or **Recheck** | The agent gets a read-only request for evidence or a fresh check. Each action runs once per card. |
| See an alert about direct input | Open Paradev to inspect the terminal. Zoom does not approve terminal permission prompts. |

Select the actual app mention even in replies. Zoom skips plain text.
Routine reports are quiet. Blockers, failures and decisions mention the operator.
Only the newest thread can act on a reused terminal. Closed dated sessions stay closed.

## Try the tests first

Use a Unix host with Python 3.11+, SQLite 3.38+ and system time zone data.
The example service uses Linux with systemd. The offline suite uses synthetic
events and loopback HTTP. It needs no Zoom credentials, agent or tunnel.

```sh
git clone https://github.com/warmlyyours/paradev-zoom-bridge.git "$HOME/Projects/paradev-zoom-bridge"
cd "$HOME/Projects/paradev-zoom-bridge"
python3 -W error::ResourceWarning -m unittest -q
```

## Set up one automation

Start with a harmless test automation. **An authorized threaded reply can cause
real actions with the original agent's permissions.** Use least privilege, keep
normal approval gates and restrict the Zoom channel to the operator and bot.
Anyone added to it could read the reports. Check membership manually before
pairing and after membership changes. The bridge cannot enforce channel privacy.

### 1. Choose the workspace and configuration

Sign in to `paradev` and `codex` as the bridge user. Use a dedicated local
Paradev workspace for general chat. Verify the folder you trust and make sure
the terminal can start Codex there. On the bridge host run the following in
a private shell. Keep all IDs and configuration outside the source checkout.

```sh
umask 077
cfg="$HOME/.config/paradev-zoom-bridge"
mkdir -p "$cfg"
cp -n settings.example.json "$cfg/settings.json"
paradev automations list --json
```

Choose an automation UUID, set `ID` to it and inspect
`paradev automations get "$ID" --json`. Replace the examples in
`$cfg/settings.json`. The example IDs are intentionally fictitious.

| Setting | Value |
| --- | --- |
| `owner` | Paradev `ownerUserId` shared by the selected automations |
| `host` | Paradev host ID of the machine running this bridge |
| `chat_workspace` | Workspace ID for general questions on that machine |
| `port` | Free loopback port, default example `8743` |
| `routes[].id` and `name` | Unique automation UUID and short, distinct channel label, such as `Daily checks` |
| `routes[].host` | Automation's `targetHostId` |
| `routes[].workspace` | `v2WorkspaceId` for a pinned workspace, JSON `null` for a fresh one each run |
| `routes[].timezone` and `continued` | IANA `timezone` and Boolean `continueAgentSession` |

Keep the local host and chat workspace stable. A remote automation can still
use a general chat on the bridge host. Check that the target host and any
pinned workspaces are active. This bridge expects terminal dispatches with
host and workspace IDs.

### 2. Configure the Zoom app and webhook

1. Create an internal admin-managed General App in
   [Zoom Marketplace](https://marketplace.zoom.us/develop/create).
   Enable Zoom Chat, Chat Subscription, app mentions, interactive message
   actions and adding the app to channels. Ask your administrator to allow
   the app in channels. Verify `imchat:bot` and
   `app:channel_content:write:admin` after saving subscription changes.
2. Use a TLS reverse proxy or tunnel to send only `POST /zoom` to
   `http://127.0.0.1:8743/zoom`, adjusting the port to match your settings.
   Reject other paths. Set rate and connection limits at the proxy. Preserve
   the original body, Content-Length and Zoom signature headers. Never expose
   the Paradev API or agent terminals. The listener requires a signed request,
   including for URL validation, with a timestamp within five minutes and a
   body of at most 64 KiB.
3. Create a **private** channel named `ParaDev · Daily checks`, replacing
   `Daily checks` with the exact route name. Keep the prefix and spaces.
   The intended operator should be the only human member.
4. With the service stopped, run `python3 pair.py "$ID"` in a private
   terminal. On first use enter the app's Client ID, Client secret, Bot JID
   and webhook Secret token at the hidden prompts. Use credentials from the
   same app environment. Never paste credentials into Zoom or an issue.
5. While the listener is running, validate the public bot endpoint ending in
   `/zoom`. Use Local Test to authorize the app and add it to the channel.
   Within ten minutes select the app mention and send the displayed `pair …`
   phrase as a **top-level** message. The first pairing establishes the
   authorized Zoom account and operator. Check for `Paired`.

Pairing saves a private `pairing.json` next to the settings with mode `0600`.
Each additional route uses the same app and operator. Stop the service between
runs, add the new route and pair its UUID in its own channel. Other channel
events are ignored during pairing. The bridge refuses duplicate bindings and
requires all configured routes to be paired before startup.

### 3. Run the bridge

```sh
python3 bridge.py check
python3 -u bridge.py serve
```

`check` validates the local configuration and pairing without contacting
external systems. `serve` should print the expected number of channels.
For unattended use, stop the foreground instance first. Verify the checkout,
Python and CLI paths in the included user service, then run the following.

```sh
install -Dm644 paradev-zoom-bridge.service ~/.config/systemd/user/paradev-zoom-bridge.service
systemctl --user daemon-reload
systemctl --user enable --now paradev-zoom-bridge
journalctl --user -u paradev-zoom-bridge -n 20 -o cat
```

An unsigned `curl -i -d '{}' http://127.0.0.1:8743/zoom` should return
`401`. Test the corresponding public URL too. This verifies rejection only.
Try a selected mention and a read-only question in your private test channel.

### 4. Opt in to reports

Back up the automation prompt privately and append [the Zoom instructions](zoom-prompt.md)
once. Preserve its reporting, cleanup, scheduling and approval rules. To
support dated follow-ups, the original Codex terminal must remain open and
idle after the job finishes. Stop background services and release locks.
Idle terminals consume resources.

Only the final assistant turn can provide the summary. End it with one
plain line, optionally followed by a bare Basecamp message URL.

```text
ZOOM {"status":"ok","text":"All checks passed.\n# Results\n- 18 passed\n- 0 failed"}
```

The statuses are `ok`, `attention`, `decision` and `failed`. Use up to 650
characters for the initial summary and 2,000 for follow-ups. An optional
`report` field accepts a Basecamp message URL. A missing or rejected summary
produces a generic alert. The filters cannot recognize every secret. Keep
sensitive data out of the generated summary.

Let the next scheduled test run finish. Confirm the card, then ask a read-only
question in its thread. Check that the correct terminal answers. Avoid
manually triggering jobs with side effects for testing.

## Operation and recovery

- **No card** — Inspect the automation's next run and latest dispatches
  with `paradev automations logs "$ID" --limit 20 --json` privately. Match
  the owner, host, workspace and session type. The bridge monitors new runs
  only. Schedule checks occur about every 30 seconds with staggered catch-up
  across routes. A long outage may exceed the log window.
- **No receipt** — Check the selected app mention, paired operator, channel,
  original thread, tunnel and host clock. Busy agents can queue a reply for
  up to ten minutes. Check the original terminal before repeating an
  uncertain request. Interrupted sends are never automatically resubmitted.
  A failed network response can still result in duplicate Zoom cards.
- **General chat stopped** — Verify Codex login and any trust prompt on
  the bridge host. Recovery of an exited general chat depends on a unique
  matching unarchived introduction in Codex's local `state_5.sqlite`.
  A schema change or ambiguous match requires manual inspection.
- **Storage** — Protect `~/.config/paradev-zoom-bridge` and
  `~/.local/state/paradev-zoom-bridge`. Each automation's SQLite file holds
  thread mappings, summaries and delivery state. Preserve it across restarts.
  Local request files are cleaned up after 24 hours for handled requests.
  Remote commands can retain base64 text in terminal history. Base64 offers
  no confidentiality. Zoom, Paradev and Codex have their own retention rules.
- **Trust boundary** — Treat the bridge user, local agents, their tools and
  the paired operator as trusted. Read-only instructions cannot restrict
  arbitrary external tools or guarantee secrecy from processes using the
  same OS account. Review tool permissions before connecting a workspace.
- **Retirement** — Stop and disable the service, remove the dedicated
  webhook route, undo the prompt addition, disconnect the Zoom app and
  revoke its credentials. Archive state privately as required.

See [Zoom's channel guide](https://developers.zoom.us/docs/chat/tutorial/add-app-to-channel/)
and the [Paradev CLI reference](https://docs.paradev.com/cli/cli-reference).
Released under the [MIT license](LICENSE).
