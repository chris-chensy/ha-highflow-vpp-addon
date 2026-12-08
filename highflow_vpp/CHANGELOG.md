# Changelog

## 0.1.0

- First release.
- Ingress sign-in to HighFlow with dynamic client registration and PKCE. Default flow pastes the loopback callback address back; an optional HTTPS redirect URI completes on port 8100.
- Requests `energy:read bills:read offline_access`, and falls back to adding `schedules:manage` only when the server rejects the minimal set.
- Polls realtime telemetry every 60 s and summary, plan, bills, forecast and AEMO prices every 15 min, with exponential backoff.
- Publishes one MQTT device, HighFlow VPP, with discovery for the Energy dashboard. Battery plan and schedule tools are refused by a hardcoded allowlist.
