"""Which sign-in methods a client may use from its network address: CRUCIBLE_AUTH_TRUSTED_NETWORKS,
as Entra ID's trusted locations, and each method's `networks` setting."""
import ipaddress

from app.config import OidcProvider, get_settings


def trusted(address: str | None) -> bool:
    try:
        ip = ipaddress.ip_address(address or "")
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in network for network in get_settings().auth.trusted_networks)


def passwords_usable(address: str | None) -> bool:
    auth = get_settings().auth
    return auth.password_enabled and (auth.password_networks == "any" or trusted(address))


def usable_providers(address: str | None) -> list[OidcProvider]:
    inside = trusted(address)
    return [provider for provider in get_settings().auth.providers if provider.networks == "any" or inside]
