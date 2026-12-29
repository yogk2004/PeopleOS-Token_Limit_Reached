# Concierge pack

The one conversation surface behind web chat, Slack and Teams. Pipeline (brief §11.1):

| Stage | What happens | Model |
|---|---|---|
| Identify | The channel adapter resolved the person; the principal is theirs, never the bot's | no |
| Conversation | The message is filed under the person's active conversation for that channel (`conversations.py`): one is opened or resumed per visit, closed on leaving Chat, sign-out, tab close or after `CHAT_IDLE_MINUTES` of quiet; closing it expires every unconsumed confirmation | no |
| Sensitive check | `helpdesk/screen.py` regexes; a hit goes encrypted to the ICC vault and stops | no |
| Intent | exact commands → embedding nearest-intent over `intents.yaml` phrases (local bge-small) → T1 `concierge_intent` only if still ambiguous | last resort |
| Plan | dates, counts and leave types parsed in code; missing slots are asked for | no |
| Policy + confirm | preview with balances from the ledger and the name of the person who will decide ("Earned leave over three days at short notice goes to Meera Rao, your manager, for one tap."); every write waits for "Yes" | no |
| Act or route | leave → `leave.requested`; resignation → `hr.resignation.submitted`; approvals → `tasks.decide` (reserved ones only get a link to the secure page). The reply names who holds it and says the outcome lands in the Inbox | no |
| Explain | `explain.py`: "what is happening with my leave request" gathers the facts from the person's own Inbox items in code; a T1 call (`task_class: explain`, names tokenised, P0/P1 only) may phrase them, but every name, date and number must appear in the facts or a template is used; the reply links "Open in Inbox" and "Open full run" | T1, checked |
| Answer | handbook questions go to the helpdesk flow (RAG with citations, semantic cache) | T1 with cache |

Decisions and notices never appear in the thread: tasks assigned to the person, their own
requests ("Waiting on Meera Rao (manager)") and notifications live in the Inbox (`/inbox`); chat
links there. Other packs add intents by shipping `intents.yaml` with `handler: file.py:function`.
Every message is stored masked in `chat_message`; complaint text is never stored in chat.

API: `POST /api/chat/messages` `{text | action_value, channel, conversation_id?}` →
`{reply, conversation_id}`; `GET /api/chat/messages[?conversation_id]` → the active (or named)
conversation's messages; `GET /api/chat/conversations`, `POST /api/chat/conversations {channel}`
(open or resume), `GET /api/chat/conversations/{id}/messages` (read-only transcript),
`POST /api/chat/conversations/{id}/close`. All through the PDP, own data only.
Tests: `tests/test_pack_concierge.py`, `tests/test_chat_conversations.py`, `tests/test_inbox.py`
(explain), `tests/test_ui_chat_history.py`.
