# Security

## What agentd is

`agentd` is a local socket server that, by design:

- **writes files** inside your Godot project,
- **runs your game** headlessly,
- **executes whatever game code your project contains**.

Anyone who can send it an authenticated request can do all three. Treat it as remote code
execution for the local user, not as a read-only inspector.

## Defaults

| Control | Default |
|---|---|
Bind address | `127.0.0.1` - hard-coded in `agentd.gd`, not a setting |
Port | `9701` |
Auth | random 24-hex token per start, printed on the `AGENTD_READY` line |
Path confinement | `edit`, `read` and `write` all require a `res://` path, so they cannot address the rest of the disk |
Scope | one project (`res://` fixed at launch) |

## Rules

1. **Never expose the port.** There is no TLS, and the only throttling is a fixed window of 500
   requests per second per daemon (`-32002`, `AGENTD_RL_MAX`). Do not port-forward it, do not put it
   behind a public reverse proxy, do not bind it to `0.0.0.0`.
2. **Keep the token out of your repo.** It is printed to the daemon's stdout only. Do not paste it
   into a README, a commit, or a chat log that gets stored.
3. **Do not run it on a multi-user machine** unless you accept that other local users may reach
   loopback ports depending on your OS configuration.
4. **Review what your agent asks for.** `run` executes your game; if you imported untrusted assets
   or GDExtensions, that is what runs.

## Known weaknesses

- The token is printed to **stdout** on the `AGENTD_READY` line. If you pipe daemon output into a
  CI log or a shared transcript, that log contains the token.
- Token comparison is a plain string compare, not constant-time. Only meaningful on loopback.
- The rate limit is a fixed one-second window, not a token bucket, so a client can burst up to the
  cap twice across a window boundary. It exists to stop a runaway loop, not an attacker.
- `check` writes a temporary probe to `res://agentd/_scan.gd` and deletes it afterwards. A crash
  can leave it behind; it is cleaned on next start.
- No lock file: if a human edits the same scene in the editor while the daemon saves, the last
  writer wins.

## Turning auth off

`AGENTD_NO_TOKEN=1` disables the token. Do this only for throwaway projects, and only when nothing
else is listening on the machine. A fixed token can be supplied with `AGENTD_TOKEN`.

## Reporting

This is a prototype. If you find an issue, open an issue on the repository rather than publishing
an exploit.
