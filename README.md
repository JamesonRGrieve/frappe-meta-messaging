# frappe-meta-messaging

Facebook Messenger, Instagram Direct and WhatsApp conversations in [Frappe CRM](https://github.com/frappe/crm).
When someone messages your Facebook Page, the Instagram professional account linked to it, or your WhatsApp business
number, the conversation lands on a CRM lead, and your team reads and answers it from the lead or deal.

It is a channel of the **conversations** app ([frappe-conversations](https://git.zephyrex.dev/Zephyrex/frappe-conversations)),
the CRM inbox every messaging channel shares. Conversations, leads, Communications, notifications, stored webhook
events and the **Messages** button are the inbox's. This app receives Meta's webhooks and sends through Meta's Graph
API. Lead creation, attachment copying and event retention are set in **Conversations Settings**.

- **Inbound:** a message from someone new creates a conversation and a CRM Lead (source *Facebook Messenger*,
  named from their Messenger profile when Meta allows it). Each message is a Chat Communication on the lead, so it
  shows in the lead's Activity timeline, carries over when the lead becomes a deal, and reopens the lead under
  CRM's own "reopen on new communication" setting. The lead's owner and assignees get a CRM notification.
- **Replies:** a **Messages** button on leads and deals with a conversation opens the thread and a reply box.
  Replies go out as standard messages, which Meta allows only within 24 hours of the person's last message. With
  **Human Agent Replies** on (Meta Messaging Settings), a reply after that and up to 7 days goes out with Meta's
  `HUMAN_AGENT` tag; turn it on only once Meta has granted your app the Human Agent permission. The button says
  when the window has closed.
- **Replies from Meta's inbox** (Business Suite, the Page inbox) reach the timeline too, through Messenger's
  message echoes.
- **Read receipts:** sent messages are marked Read when the person reads them.
- **Attachments:** images, audio, video and files are copied into the ERP as private files (Meta's links expire).
  Stickers and shared posts are shown as labels.

Webhook events are checked against your app secret (`X-Hub-Signature-256`), stored, and processed in the
background. A message is never recorded twice, however often Meta delivers it. An event that fails is retried
every 5 minutes, up to 5 times, then kept as Failed with its error. Once the cause is fixed (say, a disabled
channel), a System Manager can press **Retry** on the Failed event.

- **Instagram:** give the Page's Meta Channel its linked **Instagram Account ID**. Instagram DMs to that account
  then become conversations on the same channel (platform *Instagram*): leads get the source *Instagram*, names
  come from the Instagram profile (else `@username`), replies go out through the Page with the same 24-hour and
  Human Agent windows, and Instagram's read receipts mark replies Read.
- **WhatsApp:** a Meta Channel with platform *WhatsApp* is one business number of the WhatsApp Cloud API (its Phone
  Number ID and WhatsApp Business Account ID). Leads get the source *WhatsApp*, the person's number as their mobile
  number, and the name WhatsApp gives. Inside 24 hours of their last message a reply is free text. After that,
  WhatsApp delivers only an approved message template: the channel keeps the account's approved templates (synced
  daily and by its **Sync Templates** button), and each template names the lead or deal fields that fill its
  parameters (**Parameter Fields**, e.g. `first_name`). A template can be sent at any time from the reply dialog;
  free text outside 24 hours is refused. Read and failed statuses mark sent messages Read or Error (a failure is
  logged with WhatsApp's reason). Templates with header media, header or button parameters, or named parameters
  aren't offered.

> **Status:** not yet run against a live Meta app. The Frappe-backed tests run against Meta's documented request
> and response shapes.

## Install

```sh
bench get-app https://git.zephyrex.dev/Zephyrex/frappe-conversations.git
bench get-app https://git.zephyrex.dev/Zephyrex/frappe-meta-messaging.git
bench --site <site> install-app conversations
bench --site <site> install-app meta_messaging
```

Requires Frappe CRM (v16) and conversations.

## Set up

1. **Meta app.** At [developers.facebook.com](https://developers.facebook.com) create a *Business* app under your
   Business Portfolio and add the **Messenger** product. Connect your Page and generate a Page access token with
   `pages_messaging`. A system user's token doesn't expire.
2. **Meta Messaging Settings** (desk): the app's **App Secret**, a **Webhook Verify Token** of your choosing, and
   **Enabled**.
3. **Meta Channel** (desk): one per Page, with the Page ID, its access token and the user who owns its new leads.
   Link the CRM's *Facebook Page* record too if you use lead-ad sync.
4. **Webhook.** In the Meta app's Messenger settings, set the callback URL to
   `https://<site>/api/method/meta_messaging.webhook.receive` with the same verify token. Subscribe the Page to
   `messages`, `message_echoes` and `message_reads`.
5. **Instagram (optional).** Link the Instagram professional account to the Page, give the Page token
   `instagram_basic` and `instagram_manage_messages`, enter the account's ID on the Meta Channel, and in the Meta
   app's Instagram webhook use the same callback URL and verify token, subscribed to `messages` and
   `messaging_seen`.
6. **WhatsApp (optional).** Add the **WhatsApp** product to the Meta app, register the business number, and give a
   system user a token with `whatsapp_business_messaging` and `whatsapp_business_management`. Make a Meta Channel
   with platform *WhatsApp*, the number's **Phone Number ID** (not the number), the **WhatsApp Business Account
   ID** and that token; press **Sync Templates** and fill each template's **Parameter Fields**. In the app's
   WhatsApp configuration use the same callback URL and verify token, subscribed to `messages`.
7. **Names (optional).** Lead names come from the Messenger profile only with Meta's *Business Asset User Profile
   Access*. Without it, leads are named `Messenger <id>` until someone renames them.

While the Meta app is in Development mode, only people with a role on the app can message the Page through it,
which makes a test Page safe to try it on. Going live needs Meta's App Review for `pages_messaging`.

## Conversations without a lead

With **Create Leads** off, a new conversation waits in the **Meta Conversation** list until someone links it to a
lead or deal. Relinking a conversation moves its messages to the new record's timeline.

## License

AGPL-3.0-or-later
