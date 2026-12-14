// SPDX-License-Identifier: AGPL-3.0-or-later
// CRM Form Script installed by meta_messaging (install.py) for CRM Lead and CRM Deal: a "Messenger" button
// on records that have a conversation, opening its thread with a reply box. Edits made in the ERP are
// replaced on the next migrate; change this file instead. __CLASS__ and __DOCTYPE__ are filled in on install.
class __CLASS__ {
  /**
   * Offer the Messenger button only on a saved record with at least one conversation.
   * @returns {Promise<void>}
   */
  async onRender() {
    const reference = { reference_doctype: '__DOCTYPE__', reference_name: this.doc.name }
    if (!this.doc.name || !(await call('meta_messaging.outbound.has_conversations', reference))) {
      this.actions = []
      return
    }
    this.actions = [
      {
        label: __('Messenger'),
        onClick: async () => {
          const threads = await call('meta_messaging.outbound.get_threads', reference)
          let thread = threads[0]
          if (threads.length > 1) {
            const choice = await formDialog({
              title: __('Messenger conversations'),
              fields: [
                {
                  fieldname: 'conversation',
                  fieldtype: 'Select',
                  label: __('Conversation'),
                  options: threads.map((t) => ({ label: t.participant_name, value: t.name })),
                  reqd: 1,
                },
              ],
              defaults: { conversation: thread.name },
              submitLabel: __('Open'),
            })
            if (!choice) return
            thread = threads.find((t) => t.name === choice.conversation)
          }
          const fields = [{ fieldname: 'thread', fieldtype: 'HTML', options: thread.html }]
          if (thread.can_reply) {
            fields.push({ fieldname: 'message', fieldtype: 'Data', label: __('Reply'), reqd: 1 })
          }
          await formDialog({
            title: __('Messenger: {0}', [thread.participant_name]),
            fields,
            submitLabel: thread.can_reply ? __('Send') : __('Close'),
            onSubmit: async (data) => {
              if (!thread.can_reply) return
              await call('meta_messaging.outbound.send_message', { conversation: thread.name, text: data.message })
              toast.success(__('Sent on Messenger'))
            },
          })
        },
      },
    ]
  }
}
