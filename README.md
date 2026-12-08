# HighFlow VPP add-on

Home Assistant add-on that reads a HighFlow Energy / MyVPP account and publishes it as MQTT sensors. It is read-only: a hardcoded allowlist lets it call eight read tools, and every battery plan or schedule tool is refused before a request is sent.

The add-on lives in [`highflow_vpp/`](highflow_vpp/). Installation, sign-in, the entity list and the read-only guarantee are in [`highflow_vpp/DOCS.md`](highflow_vpp/DOCS.md).

## Install

This repository is **private**. The add-on store can only add a repository it can read without credentials, so a store install works only after the repository is made public. Until then, install it as a local add-on:

1. Copy the `highflow_vpp` folder into Home Assistant's `/addons` directory (the Samba or SSH add-on share on Home Assistant OS).
2. **Settings → Add-ons → Add-on store → ⋮ → Check for updates**, then open **Local add-ons**.
3. Install **HighFlow VPP**, start it, and sign in from the **HighFlow VPP** sidebar page.

When the repository is public: **Add-on store → ⋮ → Repositories** and add `https://github.com/chris-chensy/ha-highflow-vpp-addon`.

The image is built on the device from `highflow_vpp/Dockerfile` (Home Assistant's `base-python`, amd64 and aarch64). No image is published from CI.

## Sign-in, briefly

HighFlow only accepts `https` redirect URIs, or `http` on `127.0.0.1`. Ingress is neither a stable nor a cookie-free redirect, so the default flow registers a public client with PKCE and a loopback redirect. After you approve, the browser tab fails to load `http://127.0.0.1:47821/oauth/callback?code=…` and you paste that address back into the add-on. Details, the optional HTTPS callback on port 8100, and the scope behaviour are in the [docs](highflow_vpp/DOCS.md).

The add-on requests `energy:read bills:read offline_access`. The live authorization server accepts that set without a user session. `schedules:manage` is requested only if the server rejects the minimal set, and even then no battery tool is called.

## Develop

```bash
pip install -r requirements-dev.txt
ruff check . && ruff format --check .
pytest
```

Python 3.12 or newer. Tests use an in-process mock OAuth server and mock MCP server. A real HighFlow sign-in cannot run in CI.
