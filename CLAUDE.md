# frappe-meta-messaging — Agent Operating Guide

AGPL-3.0-or-later Frappe v16 app (Python 3.14) on top of Frappe CRM (`crm`): Facebook Messenger conversations on
CRM leads and deals, Instagram DMs to the Instagram account linked to a Page, and WhatsApp Cloud API chats with a
business number. No fork of Frappe or CRM: a webhook endpoint, document events from CRM's own hooks, two CRM Form
Scripts and scheduler jobs.

**Nothing has run against a live Meta app yet.** Never claim a live test. Say so in any doc or report until a
test Page round trip (message in, lead created, reply out, echo, read receipt) has passed.

## Model

- **Meta Messaging Settings** (single): App Secret and Verify Token (Password fields, filled by the pipeline from
  OpenBao), Graph API version (`graph.DEFAULT_API_VERSION`, the version Meta's Send Messages guide uses), lead
  creation, profile lookups, attachment copying, event retention. The Callback URL is a virtual field: the site's
  own `get_url()` webhook path, never stored (FDM's screen audit, 2026-12-14).
- **Meta Channel**: one per Page: Page ID (unique), Page access token (Password), lead owner, optional link to CRM's
  `Facebook Page` (named by Page ID, so the two must match). Optional `business` and `lead_type`: Data fields (not
  Links, so a site without crm_multi_company still installs), checked against CRM Business / CRM Lead Type when
  that app is there and refused when it isn't.
- **Lead origin** (Frappe CRM Expansion's request for crm_multi_company's lead filter, 2026-12-10): a new lead gets
  `crm_business`, `cmc_lead_type`, `cmc_form` ("Messenger: <Page name>") and, from a referral (an m.me link, a
  Click-to-Messenger ad, a Get Started tap from one), `cmc_utm_campaign` (ref, else "ad <ad id>") with source
  "facebook" and medium "messenger". Each only where `frappe.get_meta("CRM Lead").has_field(...)`; crm_multi_company
  is never imported. The referral is kept on the Meta Conversation until its lead exists, then never changed.
  Source: Settings → Lead Source ("Facebook Messenger" by default, created if missing), written only over an empty
  or generic stamp ("Web Form", "Website"), never over a specific one such as "Referral" (the capturers'
  precedence rule, Frappe Development Manager 2026-12-10). This work is in the post-r3 batch; 5135391 is the r3 pin.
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
- **Meta Conversation**: one per (channel, PSID), unique from `on_doctype_update`. Linked to a CRM Lead or Deal;
  `last_inbound_at` drives the reply window (`window.send_mode`): 24 hours, or 7 days with Settings → Human Agent
  Replies on, past 24 hours sent as `"messaging_type": "MESSAGE_TAG", "tag": "HUMAN_AGENT"` (Meta grants the
  Human Agent permission per app; the setting is off by default). Relinking moves its Communications.
- **Messages are Communications** (medium Chat), keyed by the custom field `meta_message_id` (unique) and linked by
  `meta_conversation`. CRM's Activity timeline shows them (rendered as email cards; CRM has no tab extension point,
  and the operator chose no fork, 2026-11-23). CRM's own Communication hooks reopen or mark leads Replied.
- **Meta Webhook Event**: every verified POST is stored raw before processing, so nothing is lost when a job is.
  Titled "<object/event kinds> · <channel title> · <received>" (`events.summary`, which never raises).
- **Titles** (Frappe Development Manager's run-9 review): every doctype has a `title_field` with
  `show_title_field_in_link`. A channel is "<Page name> (<platform>)", or "Page <last 4 of the Page ID>" while no
  name is entered. A person Meta won't name is "Messenger contact <last 4 of the PSID>" (`common.unknown_name`),
  on the conversation and the lead alike.

## Code

- Pure (no Frappe import), unit-tested in `tests/`, `mypy --strict`: `signature.py` (HMAC over the raw body,
  handshake), `events.py` (payload → typed events, `PayloadError` on any undocumented shape), `window.py` (24 h),
  `render.py` (escaping, braces too: CRM's dialog HTML field fills `{{ }}` placeholders), `graph.py` (Send and
  User Profile calls through an injectable transport; the token never appears in an error).
- `webhook.py`: GET handshake, POST signature gate → Meta Webhook Event → queued `inbound.process_event`. Returns a
  werkzeug `Response` (plain text), which Frappe passes through.
- `inbound.py`: one event per savepoint (all its messages land or none); idempotent by message id; leads,
  attachments, read receipts, CRM notifications (type `Messenger`, added by a Property Setter); `retry_pending`
  every 5 min, `purge_events` daily; `retry_failed` behind the Failed event's Retry button (System Manager).
- `outbound.py`: whitelisted `has_conversations`, `get_threads`, `send_message` (text, or a WhatsApp `template` row)
  for sales roles with access to the lead or deal.
- `whatsapp.py`: template sync (daily scheduler `sync_all_templates`) and parameter filling; `templates.py` (pure):
  which listed templates can be sent, and filling `{{n}}`. A send and its echo can race; whichever insert comes second finds the first.
- `crm_form_script.js` → two `CRM Form Script` records (Lead, Deal) written by `install.py` on every migrate.
- `install.py` (after_install + after_migrate, idempotent): lead source, notification type, settings defaults, form
  scripts. Communication's `meta_message_id` and `meta_conversation` are fixtures (`fixtures/custom_field.json`,
  App Map rule 6), declared for the type checker in `core_fields.py` (`MetaCommunication`).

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
