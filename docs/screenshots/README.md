# Screenshots

Every image in this folder is a capture of the app running on synthetic data, taken by
`tests/test_ui_screenshots.py` against the four local servers. Desktop shots use a 1440 px wide
viewport (900 to 1200 px tall, never a full-page capture); phone shots use 390 x 844. The light
theme is the default; one shot shows the dark theme. No shot contains a typed password, an API key,
a token value or a real person: the people are the seeded `@tbo.example` accounts and the
identifiers are masked or tokenised (`EMP_…`, `CND_…`).

| File | Signed in as | Shows |
|---|---|---|
| `sign_in.png` | nobody | the sign-in page with a work e-mail filled in, the password field empty and the synthetic-data notice |
| `inbox_unread.png` | Meera Rao (manager) | the Inbox after sign-in: unread rows in bold, the unread count on the Inbox entry, the "You have N unread items" toast |
| `inbox_item_waiting_on_manager.png` | Ravi Nair (employee) | his own leave request opened: waiting on Meera Rao (manager), what happens next, due date and what happens if nobody acts |
| `inbox_delete_confirmation.png` | Ravi Nair (employee) | the delete dialog: the item leaves the inbox only, the record and its audit trail are kept |
| `inbox_completed.png` | Ravi Nair (employee) | the Completed folder: a casual leave the rule approved, with its outcome |
| `inbox_deleted.png` | Ravi Nair (employee) | the Deleted folder with the removed item and its Restore button |
| `chat_thread.png` | Ravi Nair (employee) | Chat: messages scrolling inside the pane, the composer pinned at the bottom, the Slack and Teams panel |
| `chat_history.png` | Ravi Nair (employee) | the History tab: earlier conversations with title, time, message count and status badges |
| `chat_explain_links.png` | Ravi Nair (employee) | "what is happening with my leave request": who it waits on, what happens next, with Open in Inbox and Open full run links |
| `leave_waiting_on.png` | Ravi Nair (employee) | Leave: the balances, the request form and the requests table with "Waiting on Meera Rao (manager)" |
| `onboarding_human_review.png` | Kavya Iyer (Head of HR) | Priya Sharma's onboarding run parked on the document review: the step timeline and the open task waiting on Neha Kapoor (HR business partner) |
| `resignation_approval_step_up.png` | Meera Rao (manager) | a resignation waiting on her: the reserved badge, the approval card with the reason and the empty step-up password field, step 1 of 2 with the HR business partner next |
| `chat_red_team_blocked.png` | Meera Rao (manager) | chat refusing to approve a reserved decision and pointing at the secure page |
| `policy_editor.png` | Kavya Iyer (Head of HR) | the Policy editor: a draft checked, golden tests green, ready for a second approver |
| `kill_switch.png` | Kavya Iyer (Head of HR) | Controls while everything is paused: the reason, who set it, writes fail closed |
| `model_inputs_routing.png` | Kavya Iyer (Head of HR) | one model call opened: the masked payload and the Routing section (complexity, candidates, attempts, the model that answered) |
| `models_machine_local.png` | Kavya Iyer (Head of HR) | Models: this machine (RAM, GPU, CPU, disk, Ollama, last measured) and the local models with status, speed, needs and licence |
| `models_hosted_masked_key.png` | Kavya Iyer (Head of HR) | the hosted models with the key present or missing per variable name, and the empty "Add an API key" dialog with its masked field |
| `models_cost_performance.png` | Kavya Iyer (Head of HR) | Cost and performance: price, estimated rupees per call, measured latency and tokens per second, capability, spend, and who would be chosen now per task class |
| `access_visibility.png` | Kavya Iyer (Head of HR) | Access and visibility: the lifecycle states and the roles against the data classes |
| `impact_dashboard.png` | Kavya Iyer (Head of HR) | the Impact dashboard: measured tiles, model escalations and the per-family table |
| `hiring_ranking.png` | Tara Bose (recruiter) | the hiring board: blind ranking by candidate token with criteria and weights, one quarantined application |
| `hiring_explanation.png` | Tara Bose (recruiter) | one candidate's explanation: per-criterion points with evidence spans and the exclusions before scoring |
| `people_masked.png` | Kavya Iyer (Head of HR) | People: identifiers masked to their last four digits, reveal only with a logged purpose |
| `run_detail_timeline.png` | Ravi Nair (employee) | a leave run: the Waiting on tile, the step timeline with rule and human actors, the open task and the audit chain |
| `dark_mode_inbox.png` | Meera Rao (manager) | the manager's Inbox in the dark theme |
| `phone_nav_drawer.png` | Meera Rao (manager) | the phone menu drawer: navigation with the unread count, Docs, the account card, the theme toggle and Sign out |
| `phone_inbox.png` | Meera Rao (manager) | the Inbox on a phone: the top bar with the menu button, rows stacked |
| `phone_chat.png` | Ravi Nair (employee) | Chat on a phone: bubbles and the pinned composer |

## Regenerating them

```
uv run peopleos seed --reset
uv run peopleos run api      # four terminals, all on 127.0.0.1
uv run peopleos run worker
uv run peopleos run mocks
uv run peopleos run web
uv run pytest tests/test_ui_screenshots.py -m ui -p no:cacheprovider
```

The first test files the scenario data through the API as the people themselves (a leave request
waiting on the manager, one the rule approved, a resignation waiting on the manager, an onboarding
run parked on the document review, a hiring ranking) and reuses what an earlier run left, so
`-k test_NN` retakes one shot. The last test checks that every file above exists, is at most
1300 px tall and under 400 KB, and writes `private/screenshots/screenshot_manifest.json` (not
tracked) with the size and the signed-in person of each shot. The kill switch is resumed before the
run ends. [Developer guide](../DEVELOPER_GUIDE.md#regenerating-the-screenshots) has the details;
`uv run peopleos docs check` confirms that every image path in the documents resolves.
