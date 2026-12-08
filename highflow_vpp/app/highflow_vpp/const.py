"""Constants shared across the add-on."""

MCP_URL = "https://api.myvpp.ai/mcp"

# schedules:manage is deliberately absent: this add-on never controls the battery.
MINIMAL_SCOPES = "energy:read bills:read offline_access"
# Only requested if the authorization server rejects MINIMAL_SCOPES.
FALLBACK_SCOPES = "energy:read bills:read schedules:manage offline_access"

# HighFlow's DCR only accepts https redirect URIs, or plain http on a loopback host.
# The browser can't reach the add-on on 127.0.0.1, so the user pastes the URL of
# the (failed) page back into the add-on UI.
LOOPBACK_REDIRECT_URI = "http://127.0.0.1:47821/oauth/callback"

CLIENT_NAME = "Home Assistant HighFlow VPP bridge (read-only)"
CLIENT_URI = "https://github.com/chris-chensy/ha-highflow-vpp-addon"

MCP_PROTOCOL_VERSION = "2025-06-18"

INGRESS_PORT = 8099
CALLBACK_PORT = 8100

BASE_TOPIC = "highflow_vpp"
DEVICE_ID = "highflow_vpp"
DEVICE_NAME = "HighFlow VPP"
