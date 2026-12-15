# frappe-meta-messaging — Agent Operating Guide

AGPL-3.0-or-later Frappe v16 app (Python 3.14) on top of Frappe CRM (`crm`) and **conversations** (the shared CRM
inbox, Zephyrex/frappe-conversations): Facebook Messenger conversations on CRM leads and deals, Instagram DMs to the
Instagram account linked to a Page, and WhatsApp Cloud API chats with a business number. It is a channel of the
inbox (FDM's design, 2026-12-15). The inbox owns:
- conversations (doctype `Conversation`), Communications (`cnv_message_id`, `cnv_conversation`) and leads;
- notifications (type `Message`);
- stored webhook events (`Inbound Event`) with their retries and purge;
- the Messages button, and Conversations Settings (lead creation, attachments, retention).

This app owns:
- the Meta Channel doctype and its registration (`conversation_channels` in hooks.py);
- the webhook;
- Meta's payloads → the inbox's `Message`s (`inbound.process`, `inbound.title`);
- sending through the Graph API (`outbound.send`, `reply_window`, `composer`);
- WhatsApp templates.

No fork of Frappe or CRM.

**Nothing has run against a live Meta app yet.** Never claim a live test. Say so in any doc or report until a
test Page round trip (message in, lead created, reply out, echo, read receipt) has passed.

## Model

- **Meta Messaging Settings** (single): App Secret and Verify Token (Password fields, filled by the pipeline from
  OpenBao), Graph API version (`graph.DEFAULT_API_VERSION`, the version Meta's Send Messages guide uses), Human Agent
  replies, profile lookups. The Callback URL is a virtual field: the site's
  own `get_url()` webhook path, never stored (FDM's screen audit, 2026-12-14).
- **Meta Channel**: one per Page: Page ID (unique), Page access token (Password), lead owner, optional link to CRM's
  `Facebook Page` (named by Page ID, so the two must match). Optional `business` and `lead_type`: Data fields (not
  Links, so a site without crm_multi_company still installs), checked against CRM Business / CRM Lead Type when
  that app is there and refused when it isn't.
- **Lead origin** (Frappe CRM Expansion's request for crm_multi_company's lead filter, 2026-12-10): the inbox writes
  it from the channel's `business` and `lead_type` and the conversation's origin.
  - The form is "<platform>: <channel title>", where the title is e.g. "Test Page (Messenger)".
  - A referral (an m.me link, a Click-to-Messenger ad, a Get Started tap from one) is passed as the message's
    `Origin`, with campaign source "facebook" (or "instagram") and the platform as medium.
  - The inbox keeps it on the conversation until the lead exists.
  - The lead source is "Facebook Messenger", "Instagram" or "WhatsApp", passed as the message's `lead_source`. The
    inbox writes it only over an empty or generic stamp.
- **Instagram** (FDM GO 2026-12-15): a channel's optional `instagram_account_id` (unique, numeric) receives
  `"object": "instagram"` webhooks; `inbound.channel_for` returns (channel, platform) from either ID. The
  conversation's `platform` is Instagram; the profile is `name,username`; the lead source is "Instagram"
  (`common.INSTAGRAM_LEAD_SOURCE`, made on first use); form "Instagram: <Page>", campaign source and medium
  "instagram"; read receipts name a `mid` (`ReadEvent.mid`) instead of a watermark. Sends go through the Page
  (`POST /<PAGE_ID>/messages`, recipient the IGSID) with the same windows.
- **WhatsApp** (FDM GO 2026-12-15, templates ruling the same day): a Meta Channel with `platform` WhatsApp is one
  business number: `page_id` holds its Phone Number ID, `whatsapp_business_account_id` its WABA, and the child
  table `whatsapp_templates` (Meta WhatsApp Template: name, language, category, parameter count, body, Parameter
  Fields) the approved templates `templates.sendable` accepts (body-only numbered parameters), synced daily and by
  the channel's Sync Templates button (`whatsapp.sync_templates`, which keeps a row's Parameter Fields while its
  parameter count holds). Inbound `"object": "whatsapp_business_account"` changes parse to MessageEvent (name from
  `contacts[].profile.name`, media by `media_id`, fetched with the token as a Bearer header) and StatusEvent:
  "read" marks the sent Communication Read, "failed" marks it Error and logs Meta's reason, "sent"/"delivered"
  change nothing. Leads get `mobile_no` "+<wa_id>" and source "WhatsApp". Outbound: free text inside 24 hours
  only; a template at any time, its parameters read from the lead or deal fields its row names, never typed text
  (`whatsapp.parameters`). No Human Agent tag on WhatsApp.
- **Conversations** are the inbox's, one per (Meta Channel, PSID/IGSID/wa_id), with `platform` Messenger,
  Instagram or WhatsApp. `last_inbound_at` drives the reply window (`outbound.reply_window`, from
  `window.send_mode`): 24 hours, or 7 days with Settings → Human Agent Replies on. Past 24 hours a reply is sent as
  `"messaging_type": "MESSAGE_TAG", "tag": "HUMAN_AGENT"`. Meta grants the Human Agent permission per app, and the
  setting is off by default.
- **Messages are the inbox's Communications** (medium Chat), keyed by Meta's message id in `cnv_message_id`.
- **Webhook bodies** are stored raw as the inbox's Inbound Events for `Meta Channel` before processing. Each is titled
  "<object/event kinds> · <channel title> · <received>" (`inbound.title`, from `events.summary`, which never raises).
- **Titles** (Frappe Development Manager's run-9 review): every doctype has a `title_field` with
  `show_title_field_in_link`. A channel is "<Page name> (<platform>)", or "Page <last 4 of the Page ID>" while no
  name is entered. A person Meta won't name is "Messenger contact <last 4 of the PSID>" (`common.unknown_name`),
  on the conversation and the lead alike.

## Code

- Pure (no Frappe import), unit-tested in `tests/`, `mypy --strict`: `signature.py` (HMAC over the raw body,
  handshake), `events.py` (payload → typed events, `PayloadError` on any undocumented shape), `window.py` (24 h),
  `render.py` (attachment labels), `graph.py` (Send and
  User Profile calls through an injectable transport; the token never appears in an error).
- `webhook.py`: GET handshake; POST signature gate → `conversations.inbound.store_event("Meta Channel", body)`.
  - A signed event is acknowledged and dropped while Meta Messaging or the inbox is off.
  - It returns a werkzeug `Response` (plain text), which Frappe passes through.
- `inbound.py`: the channel's `process` (payload → events → `inbound.record_message` / `record_read` /
  `record_status` / `remember_origin`) and `title`.
  - Lead sources: "Facebook Messenger", "Instagram", "WhatsApp".
  - Campaign source: "facebook", or "instagram" for Instagram.
  - WhatsApp mobile numbers are written as "+<wa_id>".
  - Profile lookups happen only on first contact.
  - Media is fetched by URL, or by WhatsApp media id with the token.
  - An unknown Page raises `NotRetryable`.
- `outbound.py`: the channel's `reply_window`, `composer` (WhatsApp templates as the `template` extra) and `send`
  (free text, or a WhatsApp template row).
- `whatsapp.py`: template sync (daily scheduler `sync_all_templates`) and parameter filling; `templates.py` (pure):
  which listed templates can be sent, and filling `{{n}}`.
- There are no custom fields, fixtures or form scripts of this app's own.

## Not built yet

Other message tags than Human Agent. Delivery receipts aren't stored (Communication
has no delivered state). Postbacks (apart from their referral), reactions and handovers are acknowledged and not
stored.

## Testing

The gate is `tools/ci.sh`, the *Frappe App Testing Standard*'s reference script (from frappe-new-home-warranty
1ef449b, with its ratchet step: strict basedpyright, type completeness, vulture, tsc/type-coverage/Biome on the desk
.js against tools/types/frappe.d.ts, and the scans, judged against `.ratchet-baseline.json`; change only its knob
block, propose anything else to Frappe Development Manager). CI runs on Forgejo runners on a `gate/<sha>` push. It lints, builds a
throwaway bench at prod's frappe/erpnext/payments pins plus Frappe CRM (the Zephyrex fork, `DEPS`), installs,
migrates twice, runs the site tests (`meta_messaging/**/test_*.py`) and the pure suite (`tests/`) with 100% line and
branch coverage, then uninstalls. Forgejo runs it from `.forgejo/workflows/ci.yml`; on a build runner,
`tools/runner-ci.sh <sha> <result dir>` runs it in place under a Chief of Staff GO. Never on the desktop: no tests,
lint or formatter there, and commits go in with `--no-verify`. Meta's Graph API is always a fake transport
(`common.set_graph_client`). Typecheck (pure modules, not in the gate): `uvx --python 3.14 --with types-requests mypy`.
Compile checks need Python 3.14: `ruff format` writes `except A, B:` (PEP 758).
