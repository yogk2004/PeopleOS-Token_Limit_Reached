# Concierge pack

The one conversation surface behind web chat, Slack and Teams. Pipeline (brief §11.1):

| Stage | What happens | Model |
|---|---|---|
| Identify | The channel adapter resolved the person; the principal is theirs, never the bot's | no |
| Sensitive check | `helpdesk/screen.py` regexes; a hit goes encrypted to the ICC vault and stops | no |
| Intent | exact commands → embedding nearest-intent over `intents.yaml` phrases (local bge-small) → T1 `concierge_intent` only if still ambiguous | last resort |
| Plan | dates, counts and leave types parsed in code; missing slots are asked for | no |
| Policy + confirm | preview with balances from the ledger; every write waits for “Yes” | no |
| Act or route | leave → `leave.requested`; resignation → `hr.resignation.submitted`; approvals → `tasks.decide` (reserved ones only get a link) | no |
| Answer | handbook questions go to the helpdesk flow (RAG with citations, semantic cache) | T1 with cache |

Other packs add intents by shipping `intents.yaml` with `handler: file.py:function`.
Every message is stored masked in `chat_message`; complaint text is never stored in chat.
API: `POST /api/chat/messages` `{text | action_value, channel}`, `GET /api/chat/messages`.
Tests: `tests/test_pack_concierge.py`.
