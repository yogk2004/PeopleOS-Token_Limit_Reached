"""Channel adapters (an extension package, discovered by the kernel).

Every module here that exposes `build(settings)` becomes an adapter: web (the API itself), Slack
(Socket Mode by default) and Teams (Bot Framework REST). `dispatch` turns an inbound message into
a reply through the concierge pack; `api` mounts the webhooks; `runner` is `peopleos run channels`.
Scaffold a new one with `peopleos new channel <name>`. See docs/CHANNELS.md.
"""
