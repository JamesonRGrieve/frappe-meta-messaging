# frappe-meta-messaging — Agent Operating Guide

AGPL-3.0-or-later Frappe v16 app (Python 3.14) on top of Frappe CRM (`crm`): Facebook Messenger conversations on
CRM leads and deals. No fork of Frappe or CRM: a webhook endpoint, document events from CRM's own hooks, two CRM
Form Scripts and a scheduler job. Instagram and WhatsApp are planned as further channels (`Meta Channel.platform`).

**Nothing has run against a live Meta app yet.** Never claim a live test. Say so in any doc or report until a
test Page round trip (message in, lead created, reply out, echo, read receipt) has passed.

## Model

- **Meta Messaging Settings** (single): App Secret and Verify Token (Password fields, filled by the pipeline from
  OpenBao), Graph API version (`graph.DEFAULT_API_VERSION`, the version Meta's Send Messages guide uses), lead
  creation, profile lookups, attachment copying, event retention.
- **Meta Channel**: one per Page: Page ID (unique), Page access token (Password), lead owner, optional link to CRM's
  `Facebook Page` (named by Page ID, so the two must match).
- **Meta Conversation**: one per (channel, PSID), unique from `on_doctype_update`. Linked to a CRM Lead or Deal;
  `last_inbound_at` drives the 24-hour window. Relinking moves its Communications.
- **Messages are Communications** (medium Chat), keyed by the custom field `meta_message_id` (unique) and linked by
  `meta_conversation`. CRM's Activity timeline shows them (rendered as email cards; CRM has no tab extension point,
  and the operator chose no fork, 2026-11-23). CRM's own Communication hooks reopen or mark leads Replied.
- **Meta Webhook Event**: every verified POST is stored raw before processing, so nothing is lost when a job is.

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
- `outbound.py`: whitelisted `has_conversations`, `get_threads`, `send_message` for sales roles with access to the
  lead or deal. A send and its echo can race; whichever insert comes second finds the first.
- `crm_form_script.js` → two `CRM Form Script` records (Lead, Deal) written by `install.py` on every migrate.
- `install.py` (after_install + after_migrate, idempotent).

## Not built yet

Message tags (Human Agent, 7 days) for replies outside the window: the literal Send API tag fields weren't
confirmed from Meta's docs, so outside the window the app refuses. Delivery receipts aren't stored (Communication
has no delivered state). Postbacks, reactions and handovers are acknowledged and not stored.

## Testing

Gate: `.githooks/pre-commit` runs format check, lint, `mypy --strict` and the pure tests, and CI
(`.github/workflows/ci.yml`) runs the same script. Enable it once per checkout: `git config core.hooksPath .githooks`.
Pure logic alone: `uv run --no-project --python 3.14 --with pytest python -I -m pytest`. Typecheck:
`uvx --python 3.14 --with types-requests mypy`. Lint: `uvx ruff format --check . && uvx ruff check .`.
Frappe-backed (real DB): `tests/e2e/run.sh` builds a podman bench (ERPNext v16 image + CRM at production's pin +
crm_heat_tracking from the sibling checkout + this app) and runs `bench run-tests` for this app and
crm_heat_tracking, since both hook Communication. Run it on the build runner, never the desktop: there, set
`IMAGE_DIRS` (the store's prod-parity ERPNext and MariaDB/Redis archives), `ERPNEXT_IMAGE` (the loaded parity
image), `HOST_PORTS` (`--network=host`; the runners have no `/dev/net/tun`) and `E2E_STORE` (local `/tmp`, never
NFS), pinned to the granted lanes (SOP *Build Runner Budget*). 24 + 8 tests green on 58137, 2026-11-24. Compile checks
need Python 3.14: `ruff format` writes `except A, B:` (PEP 758).
