import json
import logging
import os
import re
from urllib.parse import urlparse
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, IPvAnyNetwork, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict, SettingsError

from app.storage.registry import StoreConfig
from app.utils.multipart_config import MultipartStorageConfig

logger = logging.getLogger(__name__)
DEFAULT_SECRETS_DIR = "/run/secrets"
_SECRET_VERSION = re.compile(r"projects/[A-Za-z0-9_-]+/secrets/[A-Za-z0-9_-]+/versions/(?:[1-9][0-9]*|latest)")
_KEYED_SECRET = re.compile(r"(?:OIDC|OAUTH)_[A-Z][A-Z0-9]*_CLIENT_SECRET|CRUCIBLE_AUTH_PREVIOUS_PEPPER_[A-Z0-9]+|STORAGE_[A-Z][A-Z0-9_]*_(?:ACCESS_KEY_ID|SECRET_ACCESS_KEY|CREDENTIALS)")
# Single-store settings replaced by STORAGE_STORES; the server refuses to start while one is set.
RETIRED_STORAGE_SETTINGS = {
    "STORAGE_BACKEND": "the store's type in STORAGE_STORES",
    "UPLOAD_BUCKET": "the store's bucket in STORAGE_STORES",
    "STORAGE_READ_BUCKETS": "the store's read_buckets in STORAGE_STORES",
    "GCS_PROJECT": "the store's project in STORAGE_STORES",
    "S3_ENDPOINT_URL": "the store's endpoint_url in STORAGE_STORES",
    "S3_PUBLIC_URL": "the store's public_url in STORAGE_STORES",
    "S3_REGION": "the store's region in STORAGE_STORES",
    "S3_ACCESS_KEY_ID": "the secret STORAGE_{ID}_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY": "the secret STORAGE_{ID}_SECRET_ACCESS_KEY",
    "MULTIPART_UPLOAD_BUCKET": "the store's bucket in STORAGE_STORES",
    "MULTIPART_UPLOAD_SIGNER": "the store's service_account in STORAGE_STORES",
    "MULTIPART_UPLOAD_PROJECT": "the store's project in STORAGE_STORES",
}
MIN_CLIENT_SECRET_LENGTH = 32
# OWASP Password Storage Cheat Sheet: Argon2id configurations of equal strength, as (memory KiB, iterations).
ARGON2_FLOOR = ((47104, 1), (19456, 2), (12288, 3), (9216, 4), (7168, 5))
ORCID_ISSUERS = frozenset({"https://orcid.org", "https://sandbox.orcid.org"})
_loaded_env_files: set[str] = set()
_fetched_secrets: dict[str, str] = {}


class ConfigurationError(RuntimeError):
    pass


class FeatureDisabled(Exception):
    def __init__(self, feature: str, message: str | None = None):
        super().__init__(message or f"{feature} is not enabled on this server")
        self.feature = feature


def optional_env(name: str) -> str | None:
    """A trimmed environment variable, matched regardless of case like the settings; None when
    unset or blank."""
    value = os.environ.get(name)
    if value is None:
        value = next((found for key, found in os.environ.items() if key.upper() == name.upper()), None)
    if value is None or not value.strip():
        return None
    return value.strip()


def _is_secret(group: type[BaseSettings], field: str) -> bool:
    return group.model_fields[field].annotation == SecretStr | None


def _read_pointed_file(name: str, path: str) -> str:
    try:
        value = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigurationError(f"{name}_FILE names a file that cannot be read ({path}): {error.__class__.__name__}") from None
    if not value.strip():
        raise ConfigurationError(f"{name}_FILE names an empty file ({path})")
    return value


def _by_upper_name(items) -> tuple[dict, set[str]]:
    found, duplicated = {}, set()
    for key, value in items:
        if key.upper() in found:
            duplicated.add(key.upper())
        found[key.upper()] = value
    return found, duplicated


def _read_secrets_file(name: str, path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigurationError(f"The {name} file in the secrets directory cannot be read ({path}): {error.__class__.__name__}") from None


def _secret_files(secrets_dir: Path | None) -> tuple[dict, set[str]]:
    paths = (path for path in secrets_dir.iterdir() if path.is_file()) if secrets_dir else ()
    return _by_upper_name((path.name, path) for path in paths)


def _given_ways(name: str, secret: bool, secrets_dir: Path | None) -> dict[str, str | None]:
    """How a setting is given, by description. The value is None for NAME_VERSION, which get_secret
    fetches later. Refuses a setting given more than one way."""
    environment, duplicated = _by_upper_name(os.environ.items())
    files, duplicated_files = _secret_files(secrets_dir)
    related = {name, f"{name}_FILE"} | ({f"{name}_VERSION"} if secret else set())
    if related & duplicated or name in duplicated_files:
        raise ConfigurationError(f"{name} is given more than once with names that differ only in case; give it one way only")
    ways: dict[str, str | None] = {}
    if environment.get(name, "").strip():
        ways[name] = environment[name]
    pointer = environment.get(f"{name}_FILE", "").strip()
    if pointer:
        ways[f"{name}_FILE"] = _read_pointed_file(name, pointer)
    if name in files:
        content = _read_secrets_file(name, files[name])
        if content.strip():
            ways[f"a {name} file in the secrets directory"] = content
    if secret and environment.get(f"{name}_VERSION", "").strip():
        ways[f"{name}_VERSION"] = None
    if len(ways) > 1:
        raise ConfigurationError(f"{name} is given more than one way ({', '.join(ways)}); give it one way only")
    return ways


class SecretSources(PydanticBaseSettingsSource):
    """Reads each setting from exactly one of: a file named by NAME_FILE, a file NAME in the secrets
    directory, or the NAME environment variable. For secrets, NAME_VERSION (fetched later by
    get_secret) also counts as a way. Names match regardless of case; a blank value (empty or only
    spaces) counts as not given. A setting given more than one way is an error."""

    def __init__(self, settings_cls: type[BaseSettings], secrets_dir: str | None):
        super().__init__(settings_cls)
        self.secrets_dir = Path(secrets_dir) if secrets_dir else None

    def get_field_value(self, field, field_name):
        raise NotImplementedError

    def __call__(self) -> dict[str, str]:
        values = {}
        for field, info in self.settings_cls.model_fields.items():
            name = self.settings_cls.env_name(field)
            for value in _given_ways(name, _is_secret(self.settings_cls, field), self.secrets_dir).values():
                if value is not None:
                    values[info.validation_alias if isinstance(info.validation_alias, str) else field] = value.strip()
        return values


class SettingsGroup(BaseSettings):
    """One area of settings. Each setting is read from exactly one of NAME_FILE, a file NAME in the
    secrets directory (as Docker and Kubernetes mount secrets), or the NAME environment variable.
    Values are trimmed, and a blank value counts as not given."""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore", env_ignore_empty=True, str_strip_whitespace=True)

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings):
        return (init_settings, SecretSources(settings_cls, file_secret_settings.secrets_dir))

    @classmethod
    def env_name(cls, field: str) -> str:
        alias = cls.model_fields[field].validation_alias
        if isinstance(alias, str):
            return alias.upper()
        return (cls.model_config.get("env_prefix", "") + field).upper()

    def missing(self, *fields: str) -> list[str]:
        """Environment names of the given fields that have no value (secrets may also be given as a
        Secret Manager version)."""
        found = []
        for field in fields:
            value = getattr(self, field)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if value:
                continue
            name = self.env_name(field)
            version = optional_env(f"{name}_VERSION")
            if _is_secret(type(self), field) and version is not None and _SECRET_VERSION.fullmatch(version):
                continue
            found.append(name)
        return found

    def problems(self, settings: "Settings") -> list[str]:
        return []

    def in_use(self) -> bool:
        return getattr(self, "enabled", True)


class DatabaseSettings(SettingsGroup):
    model_config = SettingsConfigDict(env_prefix="DB_")

    server: str | None = None
    username: str | None = None
    database: str | None = None
    password: SecretStr | None = Field(None, validation_alias="PGDB_PW")
    pool_size: int = 15
    max_overflow: int = 15
    pool_timeout: int = 30
    pool_recycle: int = 1800
    expected_revisions: str | None = Field(None, validation_alias="EXPECTED_DB_REVISIONS")

    def problems(self, settings: "Settings") -> list[str]:
        return self.missing("server", "username", "database", "password")


class SecuritySettings(SettingsGroup):
    model_config = SettingsConfigDict(env_prefix="CRUCIBLE_")

    secret_key: SecretStr | None = None
    cursor_signing_key: SecretStr | None = None
    cursor_signing_keys: SecretStr | None = None
    cursor_active_key_id: str = "v1"

    def problems(self, settings: "Settings") -> list[str]:
        return self.missing("secret_key")


class ApiSettings(SettingsGroup):
    model_config = SettingsConfigDict(env_prefix="API_")

    public_url: str | None = None
    path: str | None = None
    trgm_search_threshold: float = Field(0.3, validation_alias="TRGM_SEARCH_THRESHOLD")
    orcid_issuer: str = Field("https://orcid.org", validation_alias="ORCID_ISSUER")
    max_body_mib: int = Field(10, ge=1, le=1024, description="Largest request body the API accepts, in MiB; files go to storage through signed URLs, not through the API.")
    max_thumbnail_body_mib: int = Field(20, ge=1, le=1024, description="Largest body for creating or replacing a thumbnail, sent as base64 JSON, in MiB.")
    reserved_project_id_pattern: str | None = Field(None, validation_alias="RESERVED_PROJECT_ID_PATTERN", description="Regular expression, matched against the whole project_id ignoring case. Only an administrator may create a project with a matching project_id or rename one to or from it, and proposal sync adds people only to matching projects. Unset: no project_id is reserved.")

    @field_validator("reserved_project_id_pattern")
    @classmethod
    def _valid_pattern(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        try:
            re.compile(value)
        except re.error as error:
            raise ValueError(f"is not a valid regular expression: {error}") from None
        return value


_PROTOCOL_PARAMS = frozenset({
    "client_id", "redirect_uri", "response_type", "response_mode", "scope", "state", "nonce",
    "code_challenge", "code_challenge_method", "max_age", "request", "request_uri",
})


class OidcProvider(BaseModel):
    """One entry of CRUCIBLE_AUTH_PROVIDERS. Every field but networks, required_claims, authorization_params, max_age_supported and
    session_step_up is required, so a deployment states what it runs. The client secret stays out of this list, in OIDC_{KEY}_CLIENT_SECRET."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    key: str = Field(pattern=r"^[a-z][a-z0-9]*$", max_length=32)
    display_name: str = Field(min_length=1, max_length=100)
    issuer: str
    client_id: str = Field(min_length=1)
    scopes: str
    token_endpoint_auth_method: Literal["client_secret_basic", "client_secret_post"]
    registration: Literal["closed", "approval", "open"]
    networks: Literal["any", "trusted"] = Field("any", description="Where this provider may be used to sign in: any network, or only CRUCIBLE_AUTH_TRUSTED_NETWORKS.")
    required_claims: dict[str, str] = Field(default_factory=dict, description="Claims the ID token must carry with exactly these values, as Kubernetes' --oidc-required-claim: {\"hd\": \"lbl.gov\"} admits only that Google Workspace domain.")
    authorization_params: dict[str, str] = Field(default_factory=dict, description="Extra parameters sent to the provider's authorization endpoint, such as {\"prompt\": \"select_account\", \"hd\": \"lbl.gov\"} for Google. They cannot set the parameters the sign-in itself sends.")
    max_age_supported: bool = Field(True, description="Whether the provider honors max_age and prompt=login and reports auth_time, so it can confirm a fresh sign-in. Google does not: with false, linking it asks the person to pick the account instead, and it is not offered when a recent sign-in is required unless session_step_up allows it.")
    session_step_up: Literal["never", "trusted", "any"] = Field("never", description="For a provider with max_age_supported false: where a sign-in through it counts as recent (a step-up), although it only proves a live provider session. never, only from CRUCIBLE_AUTH_TRUSTED_NETWORKS, or any network.")
    icon: Literal["orcid", "berkeley-lab"] | None = Field(None, description="A mark the API ships, shown with the provider on sign-in pages. ORCID providers get the orcid mark unless logo_uri is set.")
    logo_uri: str | None = Field(None, max_length=65536, description="Icon shown with the provider on sign-in pages: an https address or a data:image/ URI. Without it or icon, the provider shows its initial.")
    legacy_callback: bool = Field(default=False, exclude=True)

    @field_validator("issuer")
    @classmethod
    def issuer_is_a_plain_secure_address(cls, value: str) -> str:
        parsed = urlparse(value)
        secure = parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"})
        if not secure or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("must be an https:// address (http:// only for localhost), with no user, query or fragment")
        return value

    @field_validator("scopes")
    @classmethod
    def scopes_include_openid(cls, value: str) -> str:
        if "openid" not in value.split():
            raise ValueError("must include openid")
        return value

    @field_validator("legacy_callback")
    @classmethod
    def legacy_callback_is_gone(cls, value: bool) -> bool:
        if value:
            raise ValueError("the /auth/hub/callback address was removed: register <API address>/oauth/callback/<key> with the provider, then remove legacy_callback")
        return value

    @field_validator("authorization_params")
    @classmethod
    def authorization_params_leave_the_protocol_alone(cls, value: dict[str, str]) -> dict[str, str]:
        if reserved := sorted(set(value) & _PROTOCOL_PARAMS):
            raise ValueError(f"cannot set {', '.join(reserved)}")
        return value

    @field_validator("logo_uri")
    @classmethod
    def logo_is_https_or_inline_image(cls, value: str | None) -> str | None:
        if value is not None and not (value.startswith("data:image/") or (value.startswith("https://") and urlparse(value).hostname)):
            raise ValueError("must be an https address or a data:image/ URI")
        return value

    @model_validator(mode="after")
    def one_icon(self) -> "OidcProvider":
        if self.icon is not None and self.logo_uri is not None:
            raise ValueError("set icon or logo_uri, not both")
        return self

    @model_validator(mode="after")
    def session_step_up_needs_a_provider_without_max_age(self) -> "OidcProvider":
        if self.session_step_up != "never" and self.max_age_supported:
            raise ValueError("session_step_up applies only with max_age_supported false; this provider can confirm a fresh sign-in itself")
        return self

    @property
    def is_orcid(self) -> bool:
        return self.issuer in ORCID_ISSUERS

    @property
    def mark(self) -> str | None:
        """The shipped mark to show, if any."""
        if self.icon is not None:
            return self.icon
        return "orcid" if self.is_orcid and self.logo_uri is None else None

    @property
    def secret_name(self) -> str:
        return f"OIDC_{self.key.upper()}_CLIENT_SECRET"


def trusted_redirect_uri(value: str) -> bool:
    """An address a sign-in may return to: https, or http only on localhost, with a host and no user,
    password, query or fragment. Compared exactly, so no wildcards."""
    parsed = urlparse(value)
    if parsed.username or parsed.password or parsed.fragment or parsed.query or not parsed.hostname:
        return False
    return parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"})


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})


class OAuthClient(BaseModel):
    """One entry of CRUCIBLE_AUTH_CLIENTS: a program that signs people in through this API. Every
    field is required. The secret stays out of this list, in OAUTH_{KEY}_CLIENT_SECRET."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    key: str = Field(pattern=r"^[a-z][a-z0-9]*$", max_length=32)
    client_id: str = Field(min_length=1, max_length=100)
    display_name: str = Field(min_length=1, max_length=100)
    type: Literal["confidential", "public"]
    redirect_uris: tuple[str, ...] = Field(min_length=1)

    @field_validator("redirect_uris")
    @classmethod
    def redirects_are_exact_secure_addresses(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not all(map(trusted_redirect_uri, value)):
            raise ValueError("must be https:// addresses (http:// only for localhost), with no user, query or fragment")
        return value

    @model_validator(mode="after")
    def loopback_without_port_only_for_public(self) -> "OAuthClient":
        """RFC 8252 7.3: a public client on someone's computer listens on a port chosen at run time,
        so its loopback entries name no port. A confidential client lists exact addresses."""
        for uri in self.redirect_uris:
            parsed = urlparse(uri)
            if parsed.hostname in LOOPBACK_HOSTS and parsed.port is None and self.type != "public":
                raise ValueError("a loopback redirect without a port is only for public clients")
        return self

    @property
    def secret_name(self) -> str:
        return f"OAUTH_{self.key.upper()}_CLIENT_SECRET"


class AuthSettings(SettingsGroup):
    model_config = SettingsConfigDict(env_prefix="CRUCIBLE_AUTH_")

    providers: list[OidcProvider] = Field(default_factory=list)
    clients: list[OAuthClient] = Field(default_factory=list)
    event_retention_days: int = Field(365, ge=1, description="Days the sign-in history is kept before the cleanup job removes it.")
    password_enabled: bool = False
    password_min_length: int = Field(8, ge=8, le=64, description="NIST SP 800-63B-4 sets 8 as the floor and asks 15 where the password is the only factor; raise it to 15 for that.")
    password_networks: Literal["any", "trusted"] = Field("any", description="Where password sign-in may be used: any network, or only CRUCIBLE_AUTH_TRUSTED_NETWORKS.")
    trusted_networks: list[IPvAnyNetwork] = Field(default_factory=list, description="Address ranges in CIDR notation, IPv4 or IPv6 and comma separated, from which sign-in methods limited to trusted networks may be used, as Entra ID's trusted locations.")
    argon2_memory_kib: int = Field(65536, ge=7168)
    argon2_time_cost: int = Field(3, ge=1)
    argon2_parallelism: int = Field(1, ge=1, le=16)
    pepper: SecretStr | None = None
    pepper_id: str | None = Field(None, pattern=r"^[a-z0-9]{1,32}$")
    previous_pepper_ids: list[str] = Field(default_factory=list)
    password_registration: Literal["closed", "approval", "open"] = Field("closed", description="Whether people can ask for an account with a password: closed, or approval (an administrator approves each one). open is refused, since nothing verifies who signed up.")
    password_link_hours: int = Field(24, ge=1, le=168, description="How long a one-time link to set or reset a password works.")
    device_cookie_days: int = Field(90, ge=1, le=400, description="How long a browser that signed in with a password stays known, which exempts it from the delays for unknown browsers.")
    hash_concurrency: int = Field(2, ge=1, le=32, description="Password checks running at once in each worker; each holds CRUCIBLE_AUTH_ARGON2_MEMORY_KIB of memory.")
    hash_queue: int = Field(8, ge=0, le=256, description="Password checks allowed to wait for a free slot in each worker; beyond that a check is refused at once as busy, so waiting checks cannot hold every server thread.")
    hash_wait_seconds: int = Field(10, ge=1, le=60, description="Longest a password check waits for a free slot before it is refused as busy.")
    address_free_failures: int = Field(10, ge=1, le=1000, description="Failed password and code attempts from one network address before each further attempt is delayed.")
    longest_address_delay_seconds: int = Field(60, ge=1, le=3600, description="Longest delay imposed on one network address; delays double from 2 seconds up to this.")
    max_pending_accounts: int = Field(100, ge=0, le=100000, description="Accounts that may wait for approval at once; registration is refused while the list is full, so one source cannot flood it.")

    @field_validator("providers", "clients", mode="before")
    @classmethod
    def parse_json(cls, value):
        if not isinstance(value, str):
            return value
        try:
            return json.loads(value)
        except ValueError:
            raise ValueError("is not valid JSON") from None

    @field_validator("providers")
    @classmethod
    def one_of_each(cls, value: list[OidcProvider]) -> list[OidcProvider]:
        keys = [provider.key for provider in value]
        if len(keys) != len(set(keys)):
            raise ValueError("lists the same key twice")
        if sum(provider.is_orcid for provider in value) > 1:
            raise ValueError("lists more than one ORCID provider")
        by_issuer = {}
        for provider in value:
            by_issuer.setdefault(provider.issuer, []).append(provider.key)
        if shared := next((keys for keys in by_issuer.values() if len(keys) > 1), None):
            raise ValueError(f"gives providers {', '.join(shared)} the same issuer; logins are stored per issuer, so each issuer may appear in one entry only")
        return value

    @field_validator("previous_pepper_ids", "trusted_networks", mode="before")
    @classmethod
    def comma_separated(cls, value):
        return [item.strip() for item in value.split(",") if item.strip()] if isinstance(value, str) else value

    @field_validator("previous_pepper_ids")
    @classmethod
    def pepper_ids_are_names(cls, value: list[str]) -> list[str]:
        if not all(re.fullmatch(r"[a-z0-9]{1,32}", item) for item in value) or len(value) != len(set(value)):
            raise ValueError("must be distinct lowercase letters and digits, at most 32 each")
        return value

    @model_validator(mode="after")
    def argon2_meets_the_owasp_floor(self) -> "AuthSettings":
        if not any(self.argon2_memory_kib >= memory and self.argon2_time_cost >= iterations for memory, iterations in ARGON2_FLOOR):
            raise ValueError("CRUCIBLE_AUTH_ARGON2_MEMORY_KIB and CRUCIBLE_AUTH_ARGON2_TIME_COST are below OWASP's Argon2id floor (for example 19456 KiB with 2 iterations)")
        if self.pepper_id is not None and self.pepper_id in self.previous_pepper_ids:
            raise ValueError("CRUCIBLE_AUTH_PEPPER_ID is also listed in CRUCIBLE_AUTH_PREVIOUS_PEPPER_IDS")
        return self

    @model_validator(mode="after")
    def trusted_networks_can_be_relied_on(self) -> "AuthSettings":
        limited = (["password"] if self.password_networks == "trusted" else []) + [provider.key for provider in self.providers if "trusted" in (provider.networks, provider.session_step_up)]
        if limited and not self.trusted_networks:
            raise ValueError(f"{', '.join(limited)} may only be used from trusted networks, but CRUCIBLE_AUTH_TRUSTED_NETWORKS is empty")
        forwarded = optional_env("FORWARDED_ALLOW_IPS") or ""
        if self.trusted_networks and "*" in [item.strip() for item in forwarded.split(",")]:
            raise ValueError("CRUCIBLE_AUTH_TRUSTED_NETWORKS needs FORWARDED_ALLOW_IPS to list the proxies: with *, any client can choose the address it is seen from")
        return self

    @property
    def previous_pepper_names(self) -> list[str]:
        return [f"CRUCIBLE_AUTH_PREVIOUS_PEPPER_{item.upper()}" for item in self.previous_pepper_ids]

    @field_validator("clients")
    @classmethod
    def each_client_once(cls, value: list[OAuthClient]) -> list[OAuthClient]:
        for field in ("key", "client_id"):
            names = [getattr(client, field) for client in value]
            if len(names) != len(set(names)):
                raise ValueError(f"lists the same {field} twice")
        return value

    @property
    def orcid_provider(self) -> OidcProvider | None:
        return next((provider for provider in self.providers if provider.is_orcid), None)

    def provider(self, key: str) -> OidcProvider | None:
        return next((provider for provider in self.providers if provider.key == key), None)

    def problems(self, settings: "Settings") -> list[str]:
        found = []
        for name in [provider.secret_name for provider in self.providers] + [client.secret_name for client in self.clients if client.type == "confidential"]:
            version = optional_env(f"{name}_VERSION")
            if not (version is not None and _SECRET_VERSION.fullmatch(version)) and configured_secret(name) is None:
                found.append(name)
        if self.clients and not self.providers and not self.password_enabled:
            found.append("CRUCIBLE_AUTH_PROVIDERS")
        if self.password_enabled:
            found += self.missing("pepper", "pepper_id")
            found += [name for name in self.previous_pepper_names if configured_secret(name) is None and optional_env(f"{name}_VERSION") is None]
        return found


class HubSettings(SettingsGroup):
    model_config = SettingsConfigDict(env_prefix="HUB_AUTH_")

    enabled: bool = False
    client_id: str = "crucible-hub"
    callback_uri: str = ""
    public_api_url: str | None = None
    client_secret: SecretStr | None = None

    def problems(self, settings: "Settings") -> list[str]:
        if not self.enabled:
            return []
        found = self.missing("client_secret", "callback_uri")
        if not settings.auth.providers and not settings.auth.password_enabled:
            found.append("CRUCIBLE_AUTH_PROVIDERS")
        return found


class StorageSettings(SettingsGroup):
    configured_stores: list[StoreConfig] = Field(default_factory=list, validation_alias="STORAGE_STORES")
    default_store: str | None = Field(None, validation_alias="STORAGE_DEFAULT_STORE")
    record_bucket: str | None = Field(None, validation_alias="RECORD_BUCKET")
    file_version_retention_days: int = Field(14, ge=1, validation_alias="FILE_VERSION_RETENTION_DAYS")
    cleanup_enabled: bool = Field(False, validation_alias="STORAGE_CLEANUP_ENABLED")

    @field_validator("configured_stores", mode="before")
    @classmethod
    def parse_stores(cls, value):
        if not isinstance(value, str):
            return value
        try:
            return json.loads(value)
        except ValueError:
            raise ValueError("is not valid JSON") from None

    @model_validator(mode="after")
    def one_default_among_the_stores(self) -> "StorageSettings":
        ids = [store.id for store in self.configured_stores]
        if len(ids) != len(set(ids)):
            raise ValueError("STORAGE_STORES lists the same id twice")
        secret_names = [name for store in self.configured_stores for name in store.secret_names]
        if len(secret_names) != len(set(secret_names)):
            raise ValueError("STORAGE_STORES has two ids that differ only in - and _; their secrets would share a name")
        if self.default_store is not None and self.default_store not in ids:
            raise ValueError(f"STORAGE_DEFAULT_STORE names {self.default_store}, which STORAGE_STORES does not list")
        if self.default_store is None and len(ids) > 1:
            raise ValueError("STORAGE_DEFAULT_STORE must name one of the STORAGE_STORES")
        return self

    @property
    def stores(self) -> list[StoreConfig]:
        return list(self.configured_stores)

    @property
    def default_store_id(self) -> str | None:
        """STORAGE_DEFAULT_STORE, or the only store; None when no store is configured."""
        if self.default_store is not None:
            return self.default_store
        return self.configured_stores[0].id if len(self.configured_stores) == 1 else None

    def store(self, store_id: str | None) -> StoreConfig | None:
        """The store with this id; None when this server does not configure it (or for no id)."""
        return next((store for store in self.configured_stores if store_id is not None and store.id == store_id), None)

    @property
    def store_secret_names(self) -> list[str]:
        return [name for store in self.configured_stores for name in store.secret_names]

    def serves_files(self) -> bool:
        multipart = (optional_env("MULTIPART_UPLOAD_ENABLED") or "").lower() == "true"
        return bool(multipart or self.configured_stores)

    def in_use(self) -> bool:
        return self.serves_files() or bool(self.record_bucket)

    def problems(self, settings: "Settings") -> list[str]:
        if not self.in_use():
            return []
        if not self.configured_stores:
            return ["STORAGE_STORES"]
        return [name for store in self.configured_stores if store.type == "s3" for name in (store.access_key_name, store.secret_key_name) if not _secret_given(name)]


class IngestionSettings(SettingsGroup):
    model_config = SettingsConfigDict(env_prefix="RMQ_")

    enabled: bool = Field(False, validation_alias="INGESTION_ENABLED")
    host: str | None = None
    port: int = 5672
    user: str | None = None
    routing_suffix: str | None = None
    exchange: Literal["crucible"] | None = Field(None, description="crucible: publish to the topic exchanges crucible.ingestion and crucible.postprocessing, which rabbitmq/10-crucible-api.json declares; unset: publish to the default exchange keyed by queue name.")
    password: SecretStr | None = Field(None, validation_alias="RABBITMQ_DEFAULT_PW")

    def problems(self, settings: "Settings") -> list[str]:
        if not self.enabled:
            return []
        return self.missing("host", "user", "password", *(() if self.exchange else ("routing_suffix",)))


class PrintingSettings(SettingsGroup):
    model_config = SettingsConfigDict(env_prefix="MQTT_")

    enabled: bool = Field(False, validation_alias="PRINTING_ENABLED")
    host: str | None = None
    port: int = 8883
    username: str | None = None
    password: SecretStr | None = None

    def problems(self, settings: "Settings") -> list[str]:
        return self.missing("host", "username", "password") if self.enabled else []


class ProposalSettings(SettingsGroup):
    enabled: bool = Field(False, validation_alias="PROPOSAL_SYNC_ENABLED")
    url: str | None = Field(None, validation_alias="PROPOSAL_DB_URL")
    api_key: SecretStr | None = Field(None, validation_alias="PROPDB_APIKEY")

    def problems(self, settings: "Settings") -> list[str]:
        return self.missing("url", "api_key") if self.enabled else []


class Settings(BaseModel):
    db: DatabaseSettings
    security: SecuritySettings
    api: ApiSettings
    auth: AuthSettings
    hub: HubSettings
    storage: StorageSettings
    ingestion: IngestionSettings
    printing: PrintingSettings
    proposals: ProposalSettings


GROUPS: dict[str, type[SettingsGroup]] = {name: field.annotation for name, field in Settings.model_fields.items()}
_SECRETS: dict[str, tuple[str, str]] = {
    group.env_name(field): (name, field)
    for name, group in GROUPS.items()
    for field, info in group.model_fields.items()
    if info.annotation == SecretStr | None
}
# Sent verbatim in HTTP Basic credentials and ORCID token requests, where a stray newline breaks every sign-in.
_SINGLE_LINE_SECRETS = frozenset({"HUB_AUTH_CLIENT_SECRET", "CRUCIBLE_AUTH_PEPPER"})
_LONG_SECRETS = frozenset({"HUB_AUTH_CLIENT_SECRET", "CRUCIBLE_SECRET_KEY", "CRUCIBLE_CURSOR_SIGNING_KEY"})
_FEATURES = {"ingestion": "ingestion", "printing": "printing", "proposal_sync": "proposals"}


def require_feature(feature: str) -> None:
    if not getattr(get_settings(), _FEATURES[feature]).enabled:
        raise FeatureDisabled(feature)


def load_env_file(path: str | None = None) -> None:
    """Load KEY=value pairs into the environment without overriding it, for local runs: the named
    file, else DB_CONF_FILE, else ./.env. Never searches parent directories, so a checkout nested in
    another (a git worktree) cannot pick up the outer checkout's credentials. Once any file is
    loaded, calls without a path do nothing, so a later default lookup cannot mix in a different file."""
    from dotenv import load_dotenv

    if path is None and _loaded_env_files:
        return
    explicit = path or optional_env("DB_CONF_FILE")
    if explicit is not None:
        if not Path(explicit).is_file():
            raise ConfigurationError(f"Environment file {explicit} does not exist")
        target = explicit
    elif Path(".env").is_file():
        target = ".env"
    else:
        return
    resolved = str(Path(target).resolve())
    if resolved not in _loaded_env_files:
        load_dotenv(target, override=False)
        _loaded_env_files.add(resolved)
        get_settings.cache_clear()


def _secrets_dir() -> str | None:
    configured = optional_env("CRUCIBLE_SECRETS_DIR")
    if configured is not None:
        if not Path(configured).is_dir():
            raise ConfigurationError(f"CRUCIBLE_SECRETS_DIR {configured} is not a directory")
        return configured
    return DEFAULT_SECRETS_DIR if Path(DEFAULT_SECRETS_DIR).is_dir() else None


@lru_cache
def get_settings() -> Settings:
    load_env_file()
    secrets_dir = _secrets_dir()
    groups, problems = {}, []
    for name, group in GROUPS.items():
        try:
            groups[name] = group(_secrets_dir=secrets_dir)
        except ValidationError as error:
            for issue in error.errors():
                if not issue["loc"]:
                    problems.append(issue["msg"].removeprefix("Value error, "))
                    continue
                location = str(issue["loc"][0])
                label = group.env_name(location) if location in group.model_fields else location.upper()
                detail = "".join(f".{step}" for step in issue["loc"][1:])
                problems.append(f"{label}{detail} ({issue['msg']})")
        except (SettingsError, OSError, UnicodeDecodeError) as error:
            raise ConfigurationError(f"Unreadable file in the secrets directory: {error.__class__.__name__}") from None
    if problems:
        raise ConfigurationError(f"Invalid settings: {', '.join(problems)}")
    return Settings(**groups)


def _keyed_secret_names() -> list[str]:
    settings = get_settings()
    auth = settings.auth
    return [provider.secret_name for provider in auth.providers] + [client.secret_name for client in auth.clients if client.type == "confidential"] + auth.previous_pepper_names + settings.storage.store_secret_names


def _secret_given(name: str) -> bool:
    version = optional_env(f"{name}_VERSION")
    return (version is not None and _SECRET_VERSION.fullmatch(version) is not None) or configured_secret(name) is not None


def configured_secret(name: str) -> str | None:
    """A secret setting given as NAME_FILE, a file in the secrets directory, or NAME, without
    Secret Manager; None when it is not given that way."""
    name = name.upper()
    if name in _keyed_secret_names():
        secrets_dir = _secrets_dir()
        given = _given_ways(name, True, Path(secrets_dir) if secrets_dir else None)
        return next((value.strip() for value in given.values() if value is not None), None)
    if name not in _SECRETS:
        raise KeyError(f"{name} is not a secret setting")
    group, field = _SECRETS[name]
    value = getattr(getattr(get_settings(), group), field)
    return value.get_secret_value() if value is not None and value.get_secret_value() else None


def optional_secret(name: str) -> str | None:
    """A secret that may be left out: its value when given any way, including NAME_VERSION; None
    when it is not given at all."""
    name = name.upper()
    if configured_secret(name) is None and optional_env(f"{name}_VERSION") is None:
        return None
    return get_secret(name)


def get_secret(name: str) -> str:
    """Return a secret setting by its environment variable name. When it is not given as NAME_FILE,
    a file in the secrets directory, or NAME, fall back to the Secret Manager version in
    `{name}_VERSION` (a full projects/.../versions/... path), fetched once and kept in memory. The
    fallback serves the Foundry until its platform delivers the secrets. Every failure is a
    ConfigurationError that names the setting and never includes the value."""
    name = name.upper()
    value = configured_secret(name)
    if value is None:
        version = optional_env(f"{name}_VERSION")
        if version is None:
            raise ConfigurationError(f"{name} is not set (set {name}_FILE, a {name} file in the secrets directory, {name}, or {name}_VERSION)")
        if not _SECRET_VERSION.fullmatch(version):
            raise ConfigurationError(f"{name}_VERSION must be a full projects/<project>/secrets/<secret>/versions/<number or latest> path")
        if version not in _fetched_secrets:
            try:
                fetched = get_gcs_secret(version)
            except Exception as error:
                raise ConfigurationError(f"{name}_VERSION could not be read: {error.__class__.__name__}") from None
            if not fetched.strip():
                raise ConfigurationError(f"{name}_VERSION names an empty secret")
            _fetched_secrets[version] = fetched
        value = _fetched_secrets[version]
    if (name in _SINGLE_LINE_SECRETS or (_KEYED_SECRET.fullmatch(name) and not name.endswith("_CREDENTIALS"))) and not (value.isascii() and value.isprintable()):
        raise ConfigurationError(f"{name} must be one line of printable ASCII")
    if (name in _LONG_SECRETS or name.startswith(("OAUTH_", "CRUCIBLE_AUTH_PEPPER", "CRUCIBLE_AUTH_PREVIOUS_PEPPER_"))) and len(value) < MIN_CLIENT_SECRET_LENGTH:
        raise ConfigurationError(f"{name} must be at least {MIN_CLIENT_SECRET_LENGTH} characters")
    return value


def get_gcs_secret(secret_name: str) -> str:
    from google.cloud import secretmanager

    with secretmanager.SecretManagerServiceClient() as client:
        response = client.access_secret_version(request={"name": secret_name}, timeout=10, retry=None)
    return response.payload.data.decode("UTF-8")


def missing_required_settings() -> list[str]:
    settings = get_settings()
    return sorted({name for group in GROUPS for name in getattr(settings, group).problems(settings)})


def _warn_about_plain_http(settings) -> None:
    address = settings.hub.public_api_url or settings.api.public_url
    parts = urlparse(address) if address else None
    if parts is not None and parts.scheme == "http" and parts.hostname not in ("localhost", *LOOPBACK_HOSTS):
        logger.warning("The public address %s is plain HTTP: API keys and sessions cross the network unencrypted. Use it on this machine only, or set up HTTPS.", address)


def _retired_settings_given() -> list[str]:
    load_env_file()
    secrets_dir = _secrets_dir()
    given = []
    for name, replacement in RETIRED_STORAGE_SETTINGS.items():
        if any(optional_env(f"{name}{suffix}") is not None for suffix in ("", "_FILE", "_VERSION")) or (secrets_dir and (Path(secrets_dir) / name).is_file()):
            given.append(f"{name} (use {replacement})")
    return given


def check_settings() -> None:
    retired = _retired_settings_given()
    if retired:
        raise ConfigurationError(f"Storage is configured with STORAGE_STORES now; remove {', '.join(retired)}")
    found = missing_required_settings()
    if found:
        raise ConfigurationError(f"Missing required settings: {', '.join(found)}")
    settings = get_settings()
    if settings.auth.password_enabled:
        from app.auth.login_transactions import SignInUnavailable, public_api_url

        try:
            public_api_url()
        except (SignInUnavailable, ConfigurationError):
            raise ConfigurationError("CRUCIBLE_AUTH_PASSWORD_ENABLED needs an https:// public API address (http:// only on localhost), so passwords never cross the network in the clear") from None
    _warn_about_plain_http(settings)
    if settings.auth.password_registration == "open":
        raise ConfigurationError("CRUCIBLE_AUTH_PASSWORD_REGISTRATION=open is refused: nothing verifies who signs up with a password, so use approval and let an administrator approve each account")
    if settings.auth.clients and settings.hub.enabled:
        raise ConfigurationError("CRUCIBLE_AUTH_CLIENTS and HUB_AUTH_ENABLED are both set; list the Hub in CRUCIBLE_AUTH_CLIENTS and unset HUB_AUTH_ENABLED, HUB_AUTH_CLIENT_ID, HUB_AUTH_CALLBACK_URI and HUB_AUTH_CLIENT_SECRET")
    try:
        MultipartStorageConfig.from_env()
    except ValueError as error:
        raise ConfigurationError(f"Invalid multipart upload settings: {error}") from error


def secrets_in_use() -> list[str]:
    """The secrets a server reads at startup: every secret given any way for a feature in use."""
    settings = get_settings()
    return [
        name for name, (group, _field) in _SECRETS.items()
        if getattr(settings, group).in_use() and (configured_secret(name) is not None or optional_env(f"{name}_VERSION") is not None)
    ] + [
        name for name in _keyed_secret_names()
        if configured_secret(name) is not None or optional_env(f"{name}_VERSION") is not None
    ]


def read_secrets() -> None:
    """Read every secret given for a feature in use, into the cache requests read from, so a worker
    that cannot read one fails to start instead of failing on live traffic."""
    for name in secrets_in_use():
        get_secret(name)
