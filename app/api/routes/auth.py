from fastapi import APIRouter, Request

from app.models.response_schemas import AuthMethodRead

# Note: /account/* routes live in account.py

router = APIRouter(tags=["auth"])

@router.get("/auth/methods", response_model=list[AuthMethodRead])
def list_sign_in_methods(request: Request):
    """The ways to sign in on this deployment from the caller's network, each a `provider` value for the
    sign-in routes; empty when sign-in is off. Methods limited to trusted networks are left out elsewhere.
    With passwords usable, the last entry is `password`, which carries `registration_url` while people
    can ask for an account."""
    from app.api.browser_pages import mark_uri
    from app.auth.clients import sign_in_enabled
    from app.auth.networks import passwords_usable, usable_providers
    from app.auth.throttle import client_address
    from app.auth.password_registration import registration_open
    from app.auth.login_transactions import LOCAL_PROVIDER, SignInUnavailable, public_api_url

    if not sign_in_enabled():
        return []
    address = client_address(request)
    methods = [AuthMethodRead(key=provider.key, display_name=provider.display_name, is_orcid=provider.is_orcid, logo_uri=provider.logo_uri or (mark_uri(provider.icon) if provider.icon else None)) for provider in usable_providers(address)]
    if passwords_usable(address):
        registration_url = None
        if registration_open():
            try:
                registration_url = f"{public_api_url()}/oauth/register"
            except SignInUnavailable:
                registration_url = None
        methods.append(AuthMethodRead(key=LOCAL_PROVIDER, display_name="Password", kind="password", is_orcid=False, registration_url=registration_url))
    return methods
