# Changelog

## 0.1.1

- MQTT: the add-on no longer gives up when the Supervisor can't be asked once at start-up. It keeps asking every 30 seconds, tries the Supervisor's fixed address if the `supervisor` name doesn't resolve, and logs the exact reason (HTTP status and message, never credentials). Sensors start publishing as soon as Mosquitto is available.
- MQTT: the error text and the documentation now say a hand-set broker host for the Mosquitto add-on is `core-mosquitto`, and a `Name does not resolve` error points at it.
- Sign-in: logs which parameters the HighFlow sign-in link carries (names only), refuses to build a link without a client id, and explains HighFlow's own error page if you paste its address. Troubleshooting documents the `client_id is required` page HighFlow can show after login.

## 0.1.0

- First release.
- Ingress sign-in to HighFlow with dynamic client registration and PKCE. Default flow pastes the loopback callback address back; an optional HTTPS redirect URI completes on port 8100.
- Requests `energy:read bills:read offline_access`, and falls back to adding `schedules:manage` only when the server rejects the minimal set.
- Polls realtime telemetry every 60 s and summary, plan, bills, forecast and AEMO prices every 15 min, with exponential backoff.
- Publishes one MQTT device, HighFlow VPP, with discovery for the Energy dashboard. Battery plan and schedule tools are refused by a hardcoded allowlist.
