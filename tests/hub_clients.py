import json

HUB_TEST_CALLBACK = "https://crucible.lbl.gov/hub/auth/callback"
HUB_TEST_SECRET = "test-hub-secret-that-is-long-enough-0123"


def hub_client_environment(*callbacks: str, client_id: str = "crucible-hub", secret: str = HUB_TEST_SECRET) -> dict[str, str]:
    """The settings that register the Hub as the one confidential sign-in client."""
    hub = {"key": "hub", "client_id": client_id, "display_name": "Crucible Hub", "type": "confidential", "redirect_uris": list(callbacks or (HUB_TEST_CALLBACK,))}
    return {"CRUCIBLE_AUTH_CLIENTS": json.dumps([hub]), "OAUTH_HUB_CLIENT_SECRET": secret}


def hub_login_config(callback: str = HUB_TEST_CALLBACK, api_url: str = "https://crucible.lbl.gov/api/v3"):
    from app.auth.clients import RegisteredClient
    from app.auth.login_transactions import LoginConfig

    return LoginConfig((RegisteredClient("crucible-hub", "Crucible Hub", (callback,), "OAUTH_HUB_CLIENT_SECRET"),), api_url)
