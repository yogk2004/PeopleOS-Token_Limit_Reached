# README screenshots

The images the top-level `README.md` shows live in this folder. Every file below is a real capture
of the app running on synthetic data (1440 px wide). The ones ending in `_short` are cropped from a
taller page so each image stays about one screen long.

| File | Shows |
|---|---|
| `01_login.png` | sign-in page with the demo-accounts hint |
| `06_chat_confirm_short.png` | chat: leave balance, then a previewed leave request with its rule citation |
| `03_onboarding_timeline.png` | a running onboarding journey parked on a human review, cost per step |
| `04_approver_inbox.png` | a reserved resignation task waiting for a named human, with step-up |
| `05_red_team_blocked_short.png` | chat refusing to complete a reserved approval |
| `06_policy_editor.png` | a draft rule: diff, golden tests, shadow evaluation, second approver |
| `07_kill_switch.png` | the Controls page while everything is paused |
| `08_model_input_viewer_short.png` | one model call: masked payload, fields sent and dropped |
| `09_access_visibility_short.png` | lifecycle states and roles by data classes (top of the page) |
| `10_impact_dashboard_short.png` | measured figures and the monthly projection (top of the page) |
| `11_hiring_ranking.png` | blind ranking with criteria and evidence |

To retake one: start the four servers (`uv run peopleos run api`, `worker`, `mocks`, `web`), sign in
at http://127.0.0.1:5173 with a demo account, use a 1440 px wide window and crop the browser chrome.
A shot must never show a typed password or a token. `uv run peopleos docs check` confirms that
every image path in the README resolves.
