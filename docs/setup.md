# Setup conventions

`tuimux` assumes a small, consistent tailnet. The simplest way to have everything work from the start:

- **Enable Tailscale SSH on every computer** — `sudo tailscale up --ssh`. Phones and tablets are status-only (never SSH'd).
- **Use the same SSH username (and password) on all machines.** `tuimux` logs in as your local `$USER` by default, so a consistent username makes every box reachable with no per-host setup. Override per host with `tuimux login` when needed.
- **Give each device a tailnet name matching its hostname**, so the dashboard names line up with the machines.
- **MagicDNS is optional.** If a machine's name doesn't resolve, `tuimux` connects to its Tailscale IP instead.
- **Tag shared machines that several people log into with `tag:dev`** — the Tailscale ACL tag we use for inbound multi-user access.
