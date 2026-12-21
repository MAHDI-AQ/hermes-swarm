# Board Messaging, Mentions & Escalations

All durable coordination goes through the bus, never through hidden state or side channels.

- `hive_post(to='@coordinator', message='...', kind='info'|'need_decision'|'steer'|'verdict')` writes an append-only message and wakes the recipient.
- `hive_inbox()` on wake returns unread messages, escalation updates and artifacts. Read it before starting or continuing work.
- Mentions inside a message (`@coder_2`, `@lead_api`, `@coordinator`) notify the named seat. Use `kind='info'` for context updates without waking already-finished builders.
- Escalation ladder: worker -> `@lead`/`@coordinator` -> Primary -> human. Use `to='@parent'` to reach the parent coordinator from a child lead, and `to='human'` only from Primary for genuine ambiguity or Tier-3 approval.
- A ticket is closed by the recipient's reply or by `hive_review`/`hive_submit`; do not leave a blocker open while continuing on a different file.
- Keep plumbing invisible to the human: never paste internal IDs, raw message tags or step numbers into user-facing replies. Summarize decisions and evidence instead.

Anti-patterns: polling `hive_inbox` in a loop; multiple questions in one message with no owner; waking the whole team with `@all` for a low-priority FYI.
