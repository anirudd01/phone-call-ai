# Deploying the clinic phone-AI demo to Fly.io

This folder is a copy of `clinic-call-demo/` adapted to run on one always-on Fly.io machine
instead of this laptop. Nothing has been deployed yet: every command below creates or changes
something (and some cost money), so run them only once you have decided to.

## What you must provide first

- **Plivo Auth ID and Auth Token** from console.plivo.com (Overview page). The local demo never
  needed them because it used the logged-in `plivo` CLI. Put both in this folder's `.env`
  (`PLIVO_AUTH_ID=`, `PLIVO_AUTH_TOKEN=`). The Auth ID is also shown by `plivo account get`.
- **A card on the Fly account** (Fly requires one for all personal orgs).
- `.env` here already holds the OpenAI key (copied from the local demo) and a generated
  `DEMO_PASSWORD`; change the password if you like. It is the password for the demo page's
  browser login box (any user name).

## Deploy (Git Bash, from this folder)

```bash
cd clinic-call-demo-fly
export PATH="$HOME/.fly/bin:$PATH"
fly auth login                       # or: export FLY_API_TOKEN=... loaded from .env inside a script

# 1. Create the app (the name was free on 2026-12-03; Fly app names are global)
fly apps create clinic-demo-fly --org personal

# 2. Secrets: read from .env and piped in, so no value appears on the command line
grep -E '^(OPENAI_API_KEY|PLIVO_AUTH_ID|PLIVO_AUTH_TOKEN|DEMO_PASSWORD)=' .env \
  | fly secrets import --stage --app clinic-demo-fly
fly secrets list --app clinic-demo-fly          # names and digests only

# 3. Build remotely on Fly (no Docker needed on the laptop) and start ONE machine
fly deploy --ha=false --remote-only

# 4. Check it
fly status --app clinic-demo-fly                # one machine, state "started", region sin
fly logs --app clinic-demo-fly                  # wait for "READY: calls can be made now"
```

`fly deploy` gives a new app a free shared IPv4 and an IPv6 address automatically; no
`fly ips allocate` is needed. Non-secret settings (`PORT`, model, voice, Plivo number) are in
`fly.toml` under `[env]`. `PUBLIC_URL` defaults to `https://clinic-demo-fly.fly.dev`.

## Plivo checks after the deploy

```bash
plivo account applications list                 # "clinic-demo-fly" now exists, answer URL on fly.dev
plivo account applications list                 # "clinic-demo" (the local demo) is unchanged
```

- **Outbound:** open https://clinic-demo-fly.fly.dev, log in with `DEMO_PASSWORD`, and use **Call**.
  This works straight away; it does not need the number linked to the app.
- **Inbound:** a Plivo number can be linked to only one app. To let callers reach the Fly copy,
  re-link the number (this takes inbound calls away from the local demo until you switch back):

  ```bash
  plivo numbers update +91XXXXXXXXXX --app-id <clinic-demo-fly app id>
  # back to the local demo:
  plivo numbers update +91XXXXXXXXXX --app-id <clinic-demo app id>
  ```

## Cost (checked against docs.fly.io/about/pricing on 2026-12-03)

- The VM is `shared-cpu-1x` with 512 MB. Fly lists it at **US$3.69 a month** in its cheapest
  regions (iad, ewr). Singapore is dearer; scaling by Fly's 1 GB prices (iad $6.70, sin $8.50)
  gives **roughly US$4.70 a month** in `sin` (an estimate, the per-region table is interactive).
  256 MB would be about US$2.20 a month in iad (about US$2.80 in sin) and is probably enough.
- Bandwidth out to the internet: US$0.04 per GB in Asia Pacific. A 5-minute call moves only a few
  MB, so this is cents.
- Shared IPv4 is free. Personal orgs on the Free plan get US$5 of usage a month, which may cover
  this machine. OpenAI and Plivo call charges are the same as with the local demo.

## Tear it all down

```bash
fly apps destroy clinic-demo-fly --yes          # stops billing; removes machine, image, IPs, secrets
plivo account applications list                 # find the app_id of clinic-demo-fly
plivo account applications delete <clinic-demo-fly app id> --yes
# if you re-linked the number, point it back at clinic-demo first (see above)
```

## What differs from the local demo

| | Local demo (`clinic-call-demo/`) | Fly copy (this folder) |
|---|---|---|
| Public address | Cloudflare quick tunnel, new on every start | `https://clinic-demo-fly.fly.dev`, fixed |
| Plivo access | logged-in `plivo` CLI | REST API with `PLIVO_AUTH_ID` / `PLIVO_AUTH_TOKEN` |
| Plivo app | `clinic-demo` | `clinic-demo-fly` (never touches `clinic-demo`) |
| Demo page and `/api/*` | open on localhost | browser login, password `DEMO_PASSWORD` |
| Plivo webhooks | `/answer`, `/hangup` | `/answer/<secret>`, `/hangup/<secret>`; the secret is new on every start and sent to Plivo then |
| Server bind / port | 127.0.0.1:8000 | 0.0.0.0:8080 |
| Region | this laptop (India) | Singapore (`sin`): Fly no longer offers Mumbai (`bom`) |
| Hang up a ringing call | `DELETE /Call/{uuid}/` | same, and falls back to cancelling the call request (`DELETE /Request/{uuid}/`) |

Same as before: one call at a time, appointments in memory (reset on every deploy or restart),
call audio bridged to OpenAI Realtime unchanged. A deploy restarts the machine and ends any live
call, so do not deploy during a call.
