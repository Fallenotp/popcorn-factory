# Experimental: Slack UI Driving (`cua-driver`)

This code is for local research and experimentation only. It is not a supported production integration.

- **When it types:** Only after you set up the bot, or start the reminder with `--send`. The server and desktop drivers both type into Slack. The Mac variant refuses new sends when held. To avoid it, run Popcorn by hand.
- **Workspace and ToS risk:** Automating a desktop chat client can conflict with Slack Terms of Service, rate limits, or your org's security policy. Do not point it at production or client workspaces.
- **Fragility:** App updates, focus changes, and OS prompts can cause mis-typed messages or missed nudges.
- **Scope:** A research label does not grant permission or legal immunity. If you need reliable automation, use an authorized Slack API or CLI, or post manually.
