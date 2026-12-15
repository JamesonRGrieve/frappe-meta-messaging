// SPDX-License-Identifier: AGPL-3.0-or-later
// CRM Form Script installed by meta_messaging (install.py) for CRM Lead and CRM Deal: a "Messages" button on
// records that have a Messenger, Instagram or WhatsApp conversation, opening its thread with a reply box (and on
// WhatsApp a picker of the channel's approved templates). Edits made in the ERP are replaced on the next migrate;
// change this file instead. __CLASS__ and __DOCTYPE__ are filled in on install.

/**
 * @typedef {{ name: string, template_name: string, language: string, parameter_count: number, body: string | null }} Template
 * @typedef {{ name: string, participant_name: string, platform: string, can_reply: boolean, templates: Template[], html: string }} Thread
 */

class __CLASS__ {
  /**
   * Offer the Messages button only on a saved record with at least one conversation.
   * @this {CrmFormScript}
   * @returns {Promise<void>}
   */
  async onRender() {
    const reference = { reference_doctype: '__DOCTYPE__', reference_name: this.doc.name ?? '' }
    if (!this.doc.name || !(await call('meta_messaging.outbound.has_conversations', reference))) {
      this.actions = []
      return
    }
    this.actions = [
      {
        label: __('Messages'),
        onClick: async () => {
          const threads = /** @type {Thread[]} */ (await call('meta_messaging.outbound.get_threads', reference))
          const thread = await __CLASS__.pickThread(threads)
          if (thread) await __CLASS__.openThread(thread)
        },
      },
    ]
  }

  /**
   * The conversation to open: the only one, or the one chosen from a list.
   * @param {Thread[]} threads the record's conversations, latest first
   * @returns {Promise<Thread | undefined>}
   */
  static async pickThread(threads) {
    const first = threads[0]
    if (!first || threads.length === 1) return first
    const choice = await formDialog({
      title: __('Conversations'),
      fields: [
        {
          fieldname: 'conversation',
          fieldtype: 'Select',
          label: __('Conversation'),
          options: __CLASS__.selectOptions(
            threads.map((t) => ({ label: `${t.participant_name} (${__(t.platform)})`, value: t.name })),
          ),
          reqd: 1,
        },
      ],
      defaults: { conversation: first.name },
      submitLabel: __('Open'),
    })
    return choice ? threads.find((t) => t.name === choice.conversation) : undefined
  }

  /**
   * CRM's dialog takes a Select's options as label/value pairs; the shared field type names only a string.
   * @param {{ label: string, value: string }[]} options the choices
   * @returns {string}
   */
  static selectOptions(options) {
    return /** @type {string} */ (/** @type {unknown} */ (options))
  }

  /**
   * The thread, with a reply box inside the reply window and, on WhatsApp, the approved templates (the only thing
   * that can be sent once the window has closed; their parameters come from the lead or deal).
   * @param {Thread} thread the conversation
   * @returns {Promise<void>}
   */
  static async openThread(thread) {
    /** @type {CrmDialogField[]} */
    const fields = [{ fieldname: 'thread', fieldtype: 'HTML', options: thread.html }]
    const templates = thread.templates ?? []
    if (thread.can_reply) {
      fields.push({ fieldname: 'message', fieldtype: 'Data', label: __('Reply'), reqd: templates.length ? 0 : 1 })
    }
    if (templates.length) {
      fields.push({
        fieldname: 'template',
        fieldtype: 'Select',
        label: thread.can_reply ? __('Or send a template') : __('Template'),
        options: __CLASS__.selectOptions(
          templates.map((t) => ({ label: `${t.template_name} (${t.language})`, value: t.name })),
        ),
        reqd: thread.can_reply ? 0 : 1,
      })
    }
    const canSend = thread.can_reply || templates.length > 0
    await formDialog({
      title: __('{0}: {1}', [__(thread.platform), thread.participant_name]),
      fields,
      submitLabel: canSend ? __('Send') : __('Close'),
      onSubmit: async (data) => {
        if (!canSend) return
        if (!data.message && !data.template) {
          toast.error(__('Write a message or choose a template'))
          return
        }
        await call('meta_messaging.outbound.send_message', {
          conversation: thread.name,
          text: data.message ?? '',
          template: data.template || null,
        })
        toast.success(__('Sent on {0}', [__(thread.platform)]))
      },
    })
  }
}
