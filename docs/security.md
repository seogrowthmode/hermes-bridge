# Security notes

Read before exposing anything.

## Dashboard

- Binds `127.0.0.1:3312` by default. Change `bind_host` in `learnback/config.json` only if you understand the exposure.
- If `auth_token` is set (and not the placeholder), every GET/POST requires `?token=` or `X-Auth-Token`. Without a token set, the dashboard is **wide open to whatever network it binds** — that's an intentional footgun for tailnet-only setups, but set the token anyway.
- Auth is a single shared bearer token over the `BaseHTTPRequestHandler` stdlib server: no TLS, no CSRF, no rate limiting. Put it behind:
  - Tailscale/WireGuard (bind to the tailnet interface), or
  - an SSH tunnel (`ssh -L 3312:127.0.0.1:3312 hub`), or
  - a reverse proxy with TLS + real auth.

## Data handled

- The transcript DBs contain everything your CLIs ever said — secrets included if your agents ever echoed them. Guard hub access accordingly; the sudoers grant exposes only the allowlisted query commands, not the DBs.
- The distillation prompt forbids credentials/PII and `runner.py` auto-rejects phone/email-bearing candidates, but the model sees your digests: point `router_base` at an endpoint you trust (self-hosted router or first-party API), not a random proxy.
- Brainpack exports run through `redact_sensitive_text()` (credential-assignment patterns + high-entropy tokens), but redaction is best-effort regex, not a guarantee. Review what's in `brainpack/` before pushing to machines with broader access.

## Files that must never be committed

`.gitignore` covers them, but the list: `learnback/config.json` (endpoint + token), `learnback/learnback.db` (your fact queue), `knowledge/seeds.json` (your client names), `knowledge/brainpack/`, `knowledge/outbox/`, any `MEMORY.md`.

## Sudoers

Grant exactly one line, the allowlist wrapper, not the scripts' directory:

```
youruser ALL=(ALL) NOPASSWD: /opt/hermes-bridge/bridge/hermes-query-safe
```

The wrapper rejects anything outside the ten read-only verbs.
