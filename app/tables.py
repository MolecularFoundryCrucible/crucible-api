from datetime import datetime
from typing import Any, Optional, List
from pydantic import ConfigDict
from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, Boolean, Column, CheckConstraint, UniqueConstraint, BigInteger, DateTime, ForeignKey, Integer, false, func, Index, text, Text, String
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.hybrid import hybrid_property
from sqlmodel import Field, SQLModel, Relationship
from mfid import mfid
from app.config import ORCID_ISSUERS
from app.utils.general import get_utc_datetime, get_utc_isoformat


# PostgreSQL's own default names, so constraints the database named itself match their declarations.
# PostgreSQL truncates names to 63 characters; name a constraint explicitly where this pattern would exceed that.
SQLModel.metadata.naming_convention = {
    "ix": "ix_%(column_0_N_label)s",
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
    "fk": "%(table_name)s_%(column_0_N_name)s_fkey",
    "pk": "%(table_name)s_pkey",
}


def trigram_index(name: str, column: str) -> Index:
    """The GIN index pg_trgm needs for a column the name searches match by similarity."""
    return Index(name, column, postgresql_using="gin", postgresql_ops={column: "gin_trgm_ops"})


def get_mfid_value():
    x = mfid()[0]
    return(x)


def _postgres_enum(name: str, *labels: str):
    """A column that is a Postgres enum, declared as one so that a flush inserting several rows of a
    table with a generated id casts each value to the enum; as plain VARCHAR, Postgres refuses that
    batched insert. Other databases store text."""
    return String().with_variant(postgresql.ENUM(*labels, name=name), "postgresql")


ACCESS_GROUP_TYPE = _postgres_enum("access_group_type", "identity", "project", "instrument", "custom", "system", "instrument_member")
PLATFORM_ROLE = _postgres_enum("platform_role", "none", "contributor", "support", "admin")
RESOURCE_ROLE = _postgres_enum("resource_role", "viewer", "contributor", "editor", "admin", "owner")
LINK_RELATIONSHIP_TYPE = _postgres_enum("link_relationship_type", "is_derived_from", "is_part_of")


class DatasetKeywordLink(SQLModel, table=True):
    keyword_id: Optional[int] = Field(
        default=None, foreign_key="keyword.id", primary_key=True,
        index=True
    )
    dataset_id: Optional[int] = Field(
        default=None, foreign_key="dataset.id", primary_key=True
    )

class Keyword(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("keyword", name="uniquekeys"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    keyword: str
    datasets: List["Dataset"] = Relationship(back_populates="keywords", link_model=DatasetKeywordLink)
    num_datasets: Optional[int]


class Thumbnail(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    thumbnail_name: str
    thumbnail_b64str: str
    dataset_id: int = Field(foreign_key="dataset.id", index=True)
    dataset: "Dataset" = Relationship(back_populates="thumbnails")


CATALOG_FILENAME_PATH_CHECK = (
    "store_id IS NOT NULL OR ("
    "filename <> '' AND filename NOT LIKE '/%' AND filename NOT LIKE '%/' "
    "AND filename NOT LIKE '%//%' AND filename NOT IN ('.', '..') "
    "AND filename NOT LIKE './%' AND filename NOT LIKE '../%' "
    "AND filename NOT LIKE '%/./%' AND filename NOT LIKE '%/../%' "
    "AND filename NOT LIKE '%/.' AND filename NOT LIKE '%/..')"
)


class AssociatedFile(SQLModel, table=True):
    """A file of a dataset: stored, with content in the store its store_id names, or catalog-only (no
    store), a record of a file kept elsewhere."""
    model_config = ConfigDict(ignored_types=(hybrid_property,))
    __table_args__ = (
        CheckConstraint(CATALOG_FILENAME_PATH_CHECK, name="ck_associatedfile_catalog_filename_path"),
        CheckConstraint(
            "store_id IS NOT NULL OR filename !~ E'[\\x01-\\x1F\\x7F]'",
            name="ck_associatedfile_catalog_filename_controls",
        ),
        Index(
            "uq_associatedfile_catalog_dataset_filename", "dataset_id", "filename", unique=True,
            postgresql_where=text("store_id IS NULL"),
        ),
        CheckConstraint("storage_backend <> 'gcs' OR store_id IS NOT NULL", name="ck_associatedfile_stored_has_store"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    mfid: str = Field(default_factory=get_mfid_value, unique=True, index=True)
    filename: str                        # path within the dataset; a canonical relative path for catalog-only files
    storage_path: Optional[str] = Field(default=None, sa_type=Text)  # {bucket}/{key} for a stored file; a free-form location for a catalog-only one
    storage_backend: str = Field(default="gcs", sa_type=Text)  # "gcs" on every stored file (responses show the store's type instead, and ck_associatedfile_stored_has_store relies on it); a free-text label on catalog-only ones
    access_note: Optional[str] = Field(default=None, sa_type=Text)    # how to access a catalog-only file, which has no self-service path
    size: int = Field(sa_column=Column(BigInteger()))
    sha256_hash: str
    storage_version: Optional[str] = Field(default=None, sa_column=Column("storage_generation", String))  # the column keeps its earlier name
    storage_crc32c: Optional[str] = None
    sha256_verified_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    store_id: Optional[str] = None  # the STORAGE_STORES id holding a stored file; null for catalog-only records
    dataset_id: int = Field(foreign_key="dataset.id")
    dataset: "Dataset" = Relationship(back_populates='associated_files')
    ingestion_requests: List["IngestionRequest"] = Relationship(back_populates="associated_file")

    @hybrid_property
    def is_stored(self) -> bool:
        return self.store_id is not None

    @is_stored.inplace.expression
    @classmethod
    def _is_stored(cls):
        return cls.store_id.is_not(None)


class DatasetLink(SQLModel, table = True):
    child_dataset_id: Optional[int] = Field(
        default=None, foreign_key="dataset.id", primary_key=True, index=True
    )
    parent_dataset_id: Optional[int] = Field(
        default=None, foreign_key="dataset.id", primary_key=True, index = True
    )
    relationship_type: Optional[str] = Field(default=None, index=True, sa_type=LINK_RELATIONSHIP_TYPE)


class DatasetSampleLink(SQLModel, table=True):
    sample_id: Optional[int] = Field(
        default=None, foreign_key="sample.id", primary_key=True, index=True
    )
    dataset_id: Optional[int] = Field(
        default=None, foreign_key="dataset.id", primary_key=True, index=True
    )


class SampleLink(SQLModel, table=True):
    sample_id: Optional[int] = Field(
        default=None, foreign_key="sample.id", primary_key=True, index=True
    )
    parent_sample_id: Optional[int] = Field(
        default=None, foreign_key="sample.id", primary_key=True, index=True
    )
    relationship_type: Optional[str] = Field(default=None, index=True, sa_type=LINK_RELATIONSHIP_TYPE)

# date_created >> timestamp : this is the user defined date when the sample was created (can be null)
class Sample(SQLModel, table = True):
    __table_args__ = (trigram_index("idx_sample_name_trgm", "sample_name"),)

    id: Optional[int] = Field(default = None, primary_key = True)
    unique_id: str = Field(default_factory= get_mfid_value, index = True, unique = True)
    sample_name: str = Field(default = None) 
    sample_type: Optional[str] = Field(default = None)
    owner_orcid: Optional[str] = Field(default=None, index=True)
    owner_user_id: Optional[int] = Field(default=None, index=True, foreign_key="user.id")
    timestamp: Optional[str] = Field(default_factory=get_utc_isoformat)
    project_mfid: Optional[str] = Field(default=None, index=True, foreign_key="project.unique_id")
    description: Optional[str]
    datasets: List["Dataset"] = Relationship(back_populates="samples", link_model=DatasetSampleLink)
    resource: Optional["Resource"] = Relationship(
        sa_relationship_kwargs={
            "primaryjoin": "foreign(Resource.mfid)==Sample.unique_id",
            "lazy": "raise",
            "viewonly": True,
        }
    )
    parents: List["Sample"] = Relationship(
        back_populates="children",
        link_model=SampleLink,
        sa_relationship_kwargs={
            "primaryjoin": "Sample.id==SampleLink.sample_id",
            "secondaryjoin": "Sample.id==SampleLink.parent_sample_id"
        }
    )
    children: List["Sample"] = Relationship(
        back_populates="parents",
        link_model=SampleLink,
        sa_relationship_kwargs={
            "primaryjoin": "Sample.id==SampleLink.parent_sample_id",
            "secondaryjoin": "Sample.id==SampleLink.sample_id"
        }
    )

    model_config = ConfigDict(arbitrary_types_allowed=True, from_attributes=True,populate_by_name=True) #type: ignore

# previous creation_time >> timestamp : this is the user defined date when the dataset was created (can be null)
class Dataset(SQLModel, table=True):
    __table_args__ = (trigram_index("idx_dataset_name_trgm", "dataset_name"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    unique_id: str = Field(default_factory = get_mfid_value, index=True, unique=True)
    public: bool = Field(default = False, index = True)
    dataset_name: Optional[str] = Field(default = "")   
    owner_user_id: Optional[int] = Field(default=None, index=True, foreign_key="user.id")
    owner_orcid: Optional[str] = Field(default=None, index=True)
    project_mfid: Optional[str] = Field(default=None, index=True, foreign_key="project.unique_id")
    instrument_mfid: Optional[str] = Field(default=None, index=True, foreign_key="instrument.unique_id")
    source_folder: Optional[str]
    timestamp: Optional[str] = Field(default_factory=get_utc_isoformat)
    size: Optional[int] = Field(sa_column=Column(BigInteger())) 
    data_format: Optional[str]
    measurement: Optional[str]
    data_type: Optional[str]
    session_name: Optional[str]
    samples: List[Sample] = Relationship(back_populates="datasets", link_model = DatasetSampleLink)
    keywords: List[Keyword] = Relationship(back_populates="datasets", link_model=DatasetKeywordLink)
    thumbnails: List[Thumbnail] = Relationship(back_populates = "dataset")
    associated_files: List[AssociatedFile] = Relationship(back_populates = "dataset")
    resource: Optional["Resource"] = Relationship(sa_relationship_kwargs={"primaryjoin": "foreign(Resource.mfid)==Dataset.unique_id", "lazy": "raise", "viewonly": True})
    parents: List["Dataset"] = Relationship(
        back_populates="children",
        link_model=DatasetLink,
        sa_relationship_kwargs={
            "primaryjoin": "Dataset.id==DatasetLink.child_dataset_id",
            "secondaryjoin": "Dataset.id==DatasetLink.parent_dataset_id"
        }
    )
    children: List["Dataset"] = Relationship(
        back_populates="parents",
        link_model=DatasetLink,
        sa_relationship_kwargs={
            "primaryjoin": "Dataset.id==DatasetLink.parent_dataset_id",
            "secondaryjoin": "Dataset.id==DatasetLink.child_dataset_id"
        }
    )

    model_config = ConfigDict(arbitrary_types_allowed=True, from_attributes=True, populate_by_name=True) #type: ignore


class ResourceACL(SQLModel, table=True):
    __table_args__ = (
        Index(
            "ix_resourceacl_group_mfid_permission",
            "accessgroup_id",
            "mfid",
            "permission",
        ),
        Index(
            "one_owner_acl_per_resource",
            "mfid",
            unique=True,
            postgresql_where=text("permission = 'owner'"),
        ),
    )

    mfid: str = Field(foreign_key="idtype.mfid", primary_key=True, index=True, sa_type=Text)
    accessgroup_id: Optional[int] = Field(
        default=None, foreign_key="accessgroup.id", primary_key=True
    )
    read: bool = Field(index=True)
    write: bool = Field(index=True)
    # What the group was granted on this resource -- distinct from a user's
    # standing within the group (UserAccessGroupLink.role). Postgres enum
    # resource_role, shared with that column. Converted with
    # Role.from_db on read. read/write stay until phase 5 — see
    # docs/permissions.md.
    permission: str = Field(sa_type=RESOURCE_ROLE)

    accessgroup: "AccessGroup" = Relationship(back_populates="acl")


class UserAccessGroupLink(SQLModel, table=True):
    __table_args__ = (
        Index(
            "one_owner_per_group",
            "accessgroup_id",
            unique=True,
            postgresql_where=text("role = 'owner'"),
        ),
    )

    user_id: Optional[int] = Field(
        default=None, foreign_key="user.id", primary_key=True
    )
    accessgroup_id: Optional[int] = Field(
        default=None, foreign_key="accessgroup.id", primary_key=True
    )
    # Standing in the group, not a grant. Postgres enum resource_role.
    role: str = Field(sa_type=RESOURCE_ROLE)


class AccessGroup(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    group_name: str = Field(index=True, unique=True)
    group_type: str = Field(default="custom", index=True, sa_type=ACCESS_GROUP_TYPE)
    users: List["User"] = Relationship(back_populates="accessgroups", link_model=UserAccessGroupLink)
    acl: List["ResourceACL"] = Relationship(back_populates="accessgroup")


class User(SQLModel, table=True):
    __table_args__ = (
        Index("ux_user_email_lower", func.lower(text("email")), unique=True, postgresql_where=text("email IS NOT NULL")),
        Index("ix_user_username", "username", unique=True, postgresql_where=text("username IS NOT NULL")),
        Index("ix_user_pending_at", "pending_at", postgresql_where=text("pending_at IS NOT NULL")),
        UniqueConstraint("email", name="uq_user_email"),
        trigram_index("idx_user_firstname_trgm", "first_name"),
        trigram_index("idx_user_lastname_trgm", "last_name"),
        trigram_index("idx_user_username_trgm", "username"),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    first_name: str
    last_name: str
    email: Optional[str]
    unique_id: str = Field(sa_column=Column("orcid", String, nullable=False, index=True, unique=True))
    is_service_account: Optional[bool] = Field(default=False)
    username: str = Field(max_length=32)
    # Platform-wide bypass, deliberately not a group. Postgres enum platform_role.
    platform_role: str = Field(default="none", sa_type=PLATFORM_ROLE)
    last_active_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), index=True))
    disabled_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    pending_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    accessgroups: List["AccessGroup"] = Relationship(back_populates="users", link_model=UserAccessGroupLink)
    orcid_identity: Optional["UserIdentity"] = Relationship(sa_relationship_kwargs={
        "primaryjoin": f"and_(User.id == foreign(UserIdentity.user_id), UserIdentity.issuer.in_({sorted(ORCID_ISSUERS)!r}))",
        "uselist": False,
        "viewonly": True,
        "lazy": "selectin",
    })

    @property
    def profile_orcid(self) -> Optional[str]:
        """The ORCID to show for this person: their linked one. Until the backfill has run and the
        lookup setting is on, an ORCID-shaped `unique_id` still counts, unverified."""
        if self.orcid_identity is not None:
            return self.orcid_identity.subject
        from app.config import get_settings
        from app.utils.general import is_orcid

        if get_settings().auth.identity_lookup or self.is_service_account or not is_orcid(self.unique_id):
            return None
        return self.unique_id

    @property
    def profile_orcid_verified(self) -> Optional[bool]:
        if self.orcid_identity is not None:
            return self.orcid_identity.verified_at is not None
        return False if self.profile_orcid is not None else None


_IS_ORCID_ISSUER = "issuer IN ({})".format(", ".join(f"'{issuer}'" for issuer in sorted(ORCID_ISSUERS)))


class UserIdentity(SQLModel, table=True):
    __tablename__ = "user_identity"
    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_user_identity_issuer_subject"),
        Index("ux_user_identity_one_orcid", "user_id", unique=True, postgresql_where=text(_IS_ORCID_ISSUER)),
    )

    id: Optional[int] = Field(default=None, sa_column=Column(BigInteger(), primary_key=True))
    user_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True))
    issuer: str = Field(sa_column=Column(Text, nullable=False))
    subject: str = Field(sa_column=Column(String(255), nullable=False))
    label: Optional[str] = Field(default=None, sa_column=Column(String(255)))
    created_at: datetime = Field(default_factory=get_utc_datetime, sa_type=DateTime(timezone=True))
    created_by_user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, ForeignKey("user.id", ondelete="SET NULL")))
    verified_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    last_used_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))


class LocalCredential(SQLModel, table=True):
    """A person's password, kept apart from `user` so user queries and responses never touch it.
    A row exists only once a password is set, and never for a service account."""
    __tablename__ = "local_credential"

    user_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True))
    password_hash: str = Field(sa_column=Column(Text, nullable=False))
    pepper_id: Optional[str] = Field(default=None, max_length=32)
    password_changed_at: datetime = Field(sa_type=DateTime(timezone=True))
    failed_attempts: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    trusted_failed_attempts: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    blocked_until: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    locked_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))


class PasswordToken(SQLModel, table=True):
    """A one-time link to set or reset a password. Only the token's hash is stored, and each person
    has at most one live link."""
    __tablename__ = "password_token"
    __table_args__ = (
        Index("uq_password_token_live_user", "user_id", unique=True,
              postgresql_where=text("consumed_at IS NULL AND voided_at IS NULL")),
        Index("ix_password_token_expires_at", "expires_at"),
        CheckConstraint("purpose IN ('setup', 'reset')", name="ck_password_token_purpose"),
    )

    token_hash: str = Field(primary_key=True, max_length=64)
    user_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False))
    purpose: str = Field(sa_column=Column(String(16), nullable=False))
    created_by_user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True))
    created_at: datetime = Field(sa_type=DateTime(timezone=True))
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))
    consumed_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    voided_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))


class LoginThrottle(SQLModel, table=True):
    """Consecutive password failures per client address, by a keyed hash of the address."""
    __tablename__ = "login_throttle"
    __table_args__ = (Index("ix_login_throttle_last_failure_at", "last_failure_at"),)

    address_hash: str = Field(primary_key=True, max_length=64)
    consecutive_failures: int = Field(sa_column=Column(Integer, nullable=False))
    blocked_until: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    last_failure_at: datetime = Field(sa_type=DateTime(timezone=True))


class AuthEvent(SQLModel, table=True):
    __tablename__ = "auth_event"
    __table_args__ = (
        Index("ix_auth_event_at", "at"),
        Index("ix_auth_event_user_id_at", "user_id", "at"),
    )

    id: Optional[int] = Field(default=None, sa_column=Column(BigInteger(), primary_key=True))
    at: datetime = Field(default_factory=get_utc_datetime, sa_type=DateTime(timezone=True))
    event: str = Field(max_length=32)
    user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, ForeignKey("user.id", ondelete="SET NULL")))
    user_unique_id: Optional[str] = None
    actor_user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, ForeignKey("user.id", ondelete="SET NULL")))
    issuer: Optional[str] = Field(default=None, sa_column=Column(Text))
    client_address: Optional[str] = Field(default=None, sa_column=Column(Text))
    client_id: Optional[str] = Field(default=None, max_length=100)


class ApiKey(SQLModel, table=True):
    """An API key, stored only as the SHA-256 of the key: keys are 256-bit random values, so a fast
    hash is enough, and the key itself cannot be read back. Expired and revoked keys are kept."""
    __tablename__ = "api_key"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True))
    key_hash: str = Field(sa_column=Column(String(64), nullable=False, unique=True))
    key_last4: str = Field(sa_column=Column(String(4), nullable=False))
    name: Optional[str] = Field(default=None, max_length=100)
    created_at: datetime = Field(sa_type=DateTime(timezone=True))
    last_used_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    expires_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    revoked_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))


class UserPreferences(SQLModel, table=True):
    user_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True))
    preferences: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    schema_version: int = 1
    revision: int = 1
    updated_at: datetime = Field(sa_type=DateTime(timezone=True))


class ResourceSettings(SQLModel, table=True):
    """A record's settings document (projects and instruments today), validated per record type."""
    __tablename__ = "resource_settings"

    mfid: str = Field(sa_column=Column(String, ForeignKey("idtype.mfid", ondelete="CASCADE"), primary_key=True))
    settings: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    schema_version: int = 1
    revision: int = 1
    updated_at: datetime = Field(sa_type=DateTime(timezone=True))


class Worker(SQLModel, table=True):
    """A worker's registration, renewed by its heartbeat; live until last_seen_at plus the TTL in app.services.workers.live."""
    __tablename__ = "workers"
    __table_args__ = (Index("ix_workers_kind_last_seen", "kind", "last_seen_at"),)

    worker_id: str = Field(sa_column=Column(String, primary_key=True))
    kind: str
    deployment: Optional[str] = Field(default=None, sa_column=Column(String, nullable=True, index=True))
    scales_to_zero: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    capabilities: list[str] = Field(default_factory=list, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    buckets: list[str] = Field(default_factory=list, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    worker_version: Optional[str] = None
    package_version: Optional[str] = None
    registered_by: str
    registered_at: datetime = Field(sa_type=DateTime(timezone=True))
    last_seen_at: datetime = Field(sa_type=DateTime(timezone=True))


class WorkerDeployment(SQLModel, table=True):
    """What a deployment of workers declared when one of its workers last started or changed; kept, whether or
    not a worker runs, until an administrator removes it."""
    __tablename__ = "worker_deployments"

    name: str = Field(sa_column=Column(String, primary_key=True))
    kind: str
    capabilities: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    buckets: list[str] = Field(default_factory=list, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    scales_to_zero: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    worker_version: Optional[str] = None
    package_version: Optional[str] = None
    registered_by: str
    declared_at: datetime = Field(sa_type=DateTime(timezone=True))
    last_seen_at: datetime = Field(sa_type=DateTime(timezone=True))


class UserRecentResource(SQLModel, table=True):
    __table_args__ = (Index("ix_userrecentresource_user_viewed", "user_id", "viewed_at"),)

    user_id: int = Field(sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True))
    resource_mfid: str = Field(sa_column=Column(String, ForeignKey("idtype.mfid", ondelete="CASCADE"), primary_key=True))
    viewed_at: datetime = Field(sa_type=DateTime(timezone=True))


class TokenFamily(SQLModel, table=True):
    __tablename__ = "hubtokenfamily"
    __table_args__ = (Index("ix_hubtokenfamily_expiry", "expires_at", "id"),)

    id: str = Field(primary_key=True, max_length=36)
    user_unique_id: Optional[str] = Field(default=None, foreign_key="user.orcid", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    client_id: str = Field(index=True)
    created_at: datetime = Field(sa_type=DateTime(timezone=True))
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))
    last_refreshed_at: datetime = Field(sa_type=DateTime(timezone=True))
    revoked_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    auth_time: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    grant_type: Optional[str] = Field(default=None, max_length=64)


class DeviceAuthorization(SQLModel, table=True):
    """A device sign-in (RFC 8628) waiting for, or given, a person's approval in a browser."""
    __tablename__ = "device_authorization"
    __table_args__ = (Index("ix_device_authorization_expires_at", "expires_at"),)

    device_code_hash: str = Field(primary_key=True, max_length=64)
    user_code_hash: str = Field(max_length=64, unique=True)
    client_id: str = Field(max_length=100)
    created_at: datetime = Field(sa_type=DateTime(timezone=True))
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))
    interval: int = Field(default=5, sa_column=Column(Integer, nullable=False, server_default="5"))
    last_polled_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=True))
    auth_time: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    approved_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    denied_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    consumed_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    requested_from: Optional[str] = Field(default=None, max_length=45)


class RefreshToken(SQLModel, table=True):
    __tablename__ = "hubrefreshtoken"
    token_hash: str = Field(primary_key=True, max_length=64)
    family_id: str = Field(foreign_key="hubtokenfamily.id", index=True)
    generation: int
    issued_at: datetime = Field(sa_type=DateTime(timezone=True))
    spent_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    retired_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))


class AccessToken(SQLModel, table=True):
    __tablename__ = "hubaccesstoken"
    __table_args__ = (Index("ix_hubaccesstoken_expiry", "expires_at", "token_hash"),)

    token_hash: str = Field(primary_key=True, max_length=64)
    family_id: str = Field(foreign_key="hubtokenfamily.id", index=True)
    issued_at: datetime = Field(sa_type=DateTime(timezone=True))
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))


class LoginTransaction(SQLModel, table=True):
    __tablename__ = "hublogintransaction"
    __table_args__ = (
        Index("ix_hublogintransaction_expiry", "expires_at", "state_hash"),
        UniqueConstraint("start_hash", name="uq_hublogintransaction_start_hash"),
    )

    state_hash: str = Field(primary_key=True, max_length=64)
    browser_secret_hash: Optional[str] = Field(default=None, max_length=64)
    purpose: str = Field(default="sign_in", sa_column=Column(String(16), nullable=False, server_default="sign_in"))
    user_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    start_hash: Optional[str] = Field(default=None, max_length=64)
    client_id: str
    callback_uri: str
    hub_state: str
    code_challenge: str = Field(max_length=43)
    nonce: str
    provider_key: Optional[str] = Field(default=None, max_length=32)
    provider_code_verifier: Optional[str] = Field(default=None, max_length=128)
    required_user: Optional[str] = Field(default=None, max_length=255)
    session_family_id: Optional[str] = Field(default=None, max_length=64)
    created_at: datetime = Field(sa_type=DateTime(timezone=True))
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))
    consumed_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))


class LoginCode(SQLModel, table=True):
    __tablename__ = "hublogincode"
    __table_args__ = (Index("ix_hublogincode_expiry", "expires_at", "code_hash"),)

    code_hash: str = Field(primary_key=True, max_length=64)
    user_unique_id: Optional[str] = Field(default=None, foreign_key="user.orcid", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    purpose: str = Field(default="sign_in", sa_column=Column(String(16), nullable=False, server_default="sign_in"))
    issuer: Optional[str] = Field(default=None, sa_column=Column(Text))
    subject: Optional[str] = Field(default=None, max_length=255)
    label: Optional[str] = Field(default=None, max_length=255)
    client_id: str
    callback_uri: str
    code_challenge: str = Field(max_length=43)
    created_at: datetime = Field(sa_type=DateTime(timezone=True))
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))
    consumed_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    auth_time: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    session_family_id: Optional[str] = Field(default=None, max_length=64)


class Project(SQLModel, table=True):
    __table_args__ = (
        Index("ux_project_project_id_lower", func.lower(text("project_id")), unique=True),
        trigram_index("idx_project_id_trgm", "project_id"),
        trigram_index("idx_project_title_trgm", "title"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    unique_id: Optional[str] = Field(default_factory=get_mfid_value, index=True, unique=True)
    project_id: str = Field(index=True, unique=True)
    organization: str
    status: Optional[str]
    title: Optional[str]
    project_lead_orcid: Optional[str] = Field(default=None, foreign_key="user.orcid")
    lead_user_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    project_lead_email: Optional[str] = None  # stored for old-API backward compat; not exposed in new response schemas
    last_activity_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), index=True))
    proposal_sync: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    resource: Optional["Resource"] = Relationship(
        sa_relationship_kwargs={"primaryjoin": "foreign(Resource.mfid)==Project.unique_id", "lazy": "raise", "viewonly": True}
    )


# --- Resource / Identity ---

class ScientificMetadataBinary(SQLModel, table = True):
    __tablename__ = "scientific_metadata_new"
    id: Optional[int] = Field(default=None, primary_key=True)
    unique_id: str = Field(foreign_key="idtype.mfid", index=True)
    scientific_metadata: dict = Field(sa_column=Column(JSONB), default={})
    resource: Optional["Resource"] = Relationship(
        back_populates="scientific_metadata",
        sa_relationship_kwargs={"foreign_keys": "[ScientificMetadataBinary.unique_id]"}
    )
    
    __table_args__ = (
        UniqueConstraint("unique_id", name="scientific_metadata_new_unique_id_key"),
        Index(
            "ix_scientific_metadata_fts",
            func.to_tsvector(
                text("'english'"),
                func.jsonb_path_query_array(text('scientific_metadata'), text("'$[*]'")).cast(Text)
            ),
            postgresql_using="gin"
        ),
    )


class Resource(SQLModel, table=True):
    __tablename__ = "idtype"
    __table_args__ = (Index("ix_idtype_unique_id", "mfid"),)
    mfid: str = Field(default=None, primary_key=True)
    resource_type: str = Field(default=None)
    creation_time: Optional[datetime] = Field(
        default_factory=get_utc_datetime,
        sa_column=Column(DateTime(timezone=True), nullable=True, server_default=func.now()),
    )
    modification_time: Optional[datetime] = Field(
        default_factory=get_utc_datetime,
        sa_column=Column(DateTime(timezone=True), nullable=True, server_default=func.now()),
    )
    public: bool = Field(default=False)
    created_with_api_version: Optional[str] = Field(default=None)
    api_version_githash: Optional[str] = Field(default=None)
   # last_modified_by_user_id: Optional[int] = Field(default=None, index=True, foreign_key="user.unique_id")
    scientific_metadata: Optional["ScientificMetadataBinary"] = Relationship(
            back_populates="resource", 
            sa_relationship_kwargs={"foreign_keys": "[ScientificMetadataBinary.unique_id]"})
    
    deletion_requests: List["DeletionRequest"] = Relationship(
        back_populates="resource",
        sa_relationship_kwargs={"foreign_keys": "[DeletionRequest.resource_id]"}
    )
    model_config = ConfigDict(populate_by_name=True)


class ResourceEmbedding(SQLModel, table=True):
    __tablename__ = "resource_embedding"
    __table_args__ = (
        Index(
            "ix_resource_embedding_embedding_cosine",
            "embedding",
            postgresql_using="ivfflat",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_with={"lists": 100},
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    resource_mfid: str = Field(foreign_key="idtype.mfid", index=True)
    chunk_index: int
    chunk_text: str
    embedding: Any = Field(sa_column=Column(Vector(768)))
    model_name: str


class DeletionRequest(SQLModel, table=True):
    """Tracks a request to soft-delete a Dataset or Sample."""
    __table_args__ = (
        Index(
            "one_active_deletion_request_per_resource",
            "resource_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'approved')"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    resource_id: str = Field(foreign_key="idtype.mfid", index=True)
    resource: Optional["Resource"] = Relationship(
        back_populates="deletion_requests",
        sa_relationship_kwargs={"foreign_keys": "[DeletionRequest.resource_id]"}
    )
    resource_name: Optional[str] = Field(default=None)
    requester_id: str = Field(index=True)
    requester_user_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    reason: Optional[str] = Field(default=None)
    status: str = Field(default="pending", index=True)
    request_time: Optional[datetime] = Field(default_factory=get_utc_datetime, sa_type=DateTime(timezone=True))
    review_time: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    reviewer_id: Optional[str] = Field(default=None)
    reviewer_user_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    reviewer_notes: Optional[str] = Field(default=None)


class AccessGroupJoinRequest(SQLModel, table=True):
    """Tracks a request to join an access group. Currently only used for projects,
    but modeled generically since any access group could support this in the future."""
    __table_args__ = (
        Index(
            "one_pending_join_request_per_group_requester",
            "accessgroup_id",
            "requester_user_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_agjr_group_status_time", "accessgroup_id", "status", "request_time"),
        Index("ix_agjr_accessgroup_id", "accessgroup_id"),
        Index("ix_agjr_requester_id", "requester_id"),
        Index("ix_agjr_status", "status"),
        CheckConstraint("status IN ('pending', 'approved', 'rejected', 'withdrawn')", name="ck_agjr_status"),
        CheckConstraint("length(reason) <= 2000", name="ck_agjr_reason_length"),
        CheckConstraint("length(reviewer_notes) <= 2000", name="ck_agjr_reviewer_notes_length"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    accessgroup_id: int = Field(foreign_key="accessgroup.id")
    requester_id: Optional[str] = Field(default=None, foreign_key="user.orcid", sa_type=Text)
    requester_user_id: int = Field(foreign_key="user.id", index=True)
    reason: Optional[str] = Field(default=None, sa_type=Text)
    status: str = Field(default="pending", sa_type=Text)
    request_time: datetime = Field(default_factory=get_utc_datetime, sa_column=Column(DateTime(timezone=True), nullable=False))
    review_time: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    reviewer_id: Optional[str] = Field(default=None, foreign_key="user.orcid", sa_type=Text)
    reviewer_user_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    reviewer_notes: Optional[str] = Field(default=None, sa_type=Text)
    granted_role: Optional[str] = Field(default=None, sa_type=RESOURCE_ROLE)


class DeletionAuditLog(SQLModel, table=True):
    """Permanent record of every approved hard-deletion. Survives after the resource is gone."""
    id: Optional[int] = Field(default=None, primary_key=True)
    resource_id: str = Field(index=True, sa_type=Text)       # no FK — the resource row will be deleted
    resource_type: Optional[str] = Field(default=None, sa_type=Text)
    resource_name: Optional[str] = Field(default=None, sa_type=Text)
    requester_id: str = Field(index=True, sa_type=Text)
    requester_user_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    reason: Optional[str] = Field(default=None, sa_type=Text)
    request_time: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    reviewer_id: str = Field(index=True, sa_type=Text)
    reviewer_user_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    reviewer_notes: Optional[str] = Field(default=None, sa_type=Text)
    review_time: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    deleted_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False, index=True))  # set by the API at deletion time
    project_id: Optional[str] = Field(default=None, index=True)
    project_mfid: Optional[str] = Field(default=None, index=True)


# --- Instrument ---

class Instrument(SQLModel, table=True):
    __table_args__ = (
        Index("ux_instrument_instrument_id_lower", func.lower(text("instrument_id")), unique=True),
        Index("ix_instrument_instrument_id", "instrument_id", unique=True, postgresql_where=text("instrument_id IS NOT NULL")),
        trigram_index("idx_instrument_name_trgm", "instrument_name"),
        trigram_index("idx_instrument_type_trgm", "instrument_type"),
        trigram_index("idx_instrument_mfr_trgm", "manufacturer"),
    )

    id: int = Field(default=None, primary_key=True)
    unique_id: str = Field(default_factory=get_mfid_value, index=True, unique=True)
    instrument_id: Optional[str] = Field(default=None)
    other_id: Optional[str]
    other_id_source: Optional[str]
    instrument_name: str
    manufacturer: Optional[str]
    model: Optional[str]
    owner: Optional[str] = None
    owner_user_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    location: str
    description: Optional[str]
    instrument_type: Optional[str]
    # Instruments are not deleted; status tracks lifecycle. Changed through
    # POST /instruments/{id}/status, not PATCH — it is a lifecycle transition
    # with a higher bar than a metadata edit.
    status: str = Field(default="active")
    last_activity_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), index=True))


# --- Task tracking ---
class IngestionRequest(SQLModel, table=True):
    __table_args__ = (Index("ix_ingestionrequest_unpublished", "id", postgresql_where=text("published_at IS NULL AND status = 'requested'")),)

    id: Optional[int] = Field(default=None, primary_key=True)
    dataset_mfid: Optional[str] = Field(default=None, foreign_key="dataset.unique_id", index=True)
    file_mfid: Optional[str] = Field(default=None, foreign_key="associatedfile.mfid", index=True)
    file_to_upload: str
    ingestion_githash: Optional[str] = None
    ingestion_class: Optional[str] = None
    time_created: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    time_completed: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    warnings: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False, server_default=text("'[]'")))
    status: Optional[str] = None
    published_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    associated_file: Optional["AssociatedFile"] = Relationship(back_populates="ingestion_requests")


class PostprocessingRun(SQLModel, table=True):
    __table_args__ = (
        Index("ix_postprocessingrun_dataset_requested", "dataset_mfid", "requested_at"),
        Index("uq_postprocessingrun_idempotency", "requested_by_user_id", "dataset_mfid", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL")),
        CheckConstraint("status IN ('requested', 'running', 'completed', 'failed')", name="ck_postprocessingrun_status"),
        Index("ix_postprocessingrun_unpublished", "id", postgresql_where=text("published_at IS NULL AND status = 'requested'")),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    dataset_mfid: str = Field(sa_column=Column(String, ForeignKey("dataset.unique_id", ondelete="CASCADE"), nullable=False))
    pipeline: str
    parameters: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    status: str = "requested"
    error: Optional[str] = Field(default=None, sa_type=Text)
    requested_by: Optional[str] = Field(default=None, sa_column=Column(String, ForeignKey("user.orcid", ondelete="SET NULL")))
    requested_by_user_id: Optional[int] = Field(default=None, sa_column=Column(Integer, ForeignKey("user.id", ondelete="SET NULL"), index=True))
    requested_at: datetime = Field(sa_type=DateTime(timezone=True))
    started_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    finished_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    idempotency_key: Optional[str] = Field(default=None, max_length=128)
    request_fingerprint: Optional[str] = Field(default=None, max_length=64)
    published_at: Optional[datetime] = Field(default=None, sa_type=DateTime(timezone=True))
    parameters_schema_hash: Optional[str] = Field(default=None, max_length=64)
    warnings: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False, server_default=text("'[]'")))
    requester: Optional["User"] = Relationship(sa_relationship_kwargs={"foreign_keys": "[PostprocessingRun.requested_by_user_id]", "lazy": "joined"})

    @property
    def requester_unique_id(self) -> Optional[str]:
        return self.requester.unique_id if self.requester is not None else None


class PipelineRegistration(SQLModel, table=True):
    """A pipeline's description and parameters schema as a worker last declared them; offered while a deployment
    declares it or a live worker offers it (app.services.workers.catalog)."""
    __tablename__ = "pipelines"

    name: str = Field(sa_column=Column(String, primary_key=True))
    description: Optional[str] = Field(default=None, sa_type=Text)
    parameters_schema: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON().with_variant(JSONB(), "postgresql"), nullable=False))
    schema_hash: str = Field(max_length=64)
    last_seen_at: datetime = Field(sa_type=DateTime(timezone=True))


FILE_VERSION_REASONS = ("replaced", "deleted")
FILE_VERSION_WAITING = "deleted_at IS NULL AND restored_at IS NULL"


class FileVersion(SQLModel, table=True):
    """Content a file had before it was replaced or deleted: kept for FILE_VERSION_RETENTION_DAYS so it can be
    restored, then deleted from storage by `python -m app.cli storage cleanup`. Written in the same
    transaction that repoints the file, so no replaced object is forgotten. No foreign key to the
    file: a version outlives its file."""
    __tablename__ = "file_versions"
    __table_args__ = (
        CheckConstraint(f"reason IN ({', '.join(repr(reason) for reason in FILE_VERSION_REASONS)})", name="ck_file_versions_reason"),
        Index("ix_file_versions_due", "delete_after", postgresql_where=text(FILE_VERSION_WAITING)),
        Index("uq_file_versions_waiting_path", "storage_path", "store_id", unique=True, postgresql_where=text(FILE_VERSION_WAITING)),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    file_mfid: str = Field(index=True)
    dataset_mfid: str
    storage_path: str
    storage_version: Optional[str] = Field(default=None, sa_column=Column("storage_generation", String))  # the column keeps its earlier name
    size: int = Field(sa_column=Column(BigInteger(), nullable=False))
    sha256_hash: str
    storage_crc32c: Optional[str] = None
    reason: str
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    delete_after: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    deleted_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    restored_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    attempts: int = Field(default=0, sa_column=Column(Integer(), nullable=False, server_default="0"))
    failure_code: Optional[str] = None
    filename: Optional[str] = None
    store_id: str = Field(sa_column=Column(String, nullable=False))
    ingestion_requests: Optional[list[dict[str, Any]]] = Field(default=None, sa_column=Column(JSON().with_variant(JSONB(), "postgresql")))


class UploadSession(SQLModel, table=True):
    __tablename__ = "upload_sessions"
    __table_args__ = (
        Index("ix_upload_sessions_work", "protocol", "next_attempt_at"),
        Index("upload_sessions_expires_at_idx", "expires_at"),
        UniqueConstraint("owner_user_id", "dataset_mfid", "protocol", "idempotency_key", name="uq_upload_session_idempotency"),
        CheckConstraint("protocol IS NULL OR (protocol = 'gcs_xml_v1' AND state IS NOT NULL AND state IN ('initiating', 'uploading', 'finalizing', 'verifying', 'completed', 'aborting', 'aborted', 'expired', 'failed'))", name="ck_upload_session_protocol_state"),
        CheckConstraint("part_size IS NULL OR part_size > 0", name="ck_upload_session_part_size"),
        CheckConstraint("part_count IS NULL OR (part_count BETWEEN 1 AND 10000)", name="ck_upload_session_part_count"),
        UniqueConstraint("upload_id", name="upload_sessions_upload_id_key"),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    upload_id: str = Field(default_factory=get_mfid_value, sa_type=Text)
    dataset_mfid: str = Field(sa_type=Text)
    object_key: str = Field(sa_column=Column("gcs_path", Text, nullable=False))
    associated_file_name: str = Field(sa_type=Text)   # relative filename within the dataset: "{safe_filename}"
    owner_user_id: str = Field(sa_type=Text)
    user_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    size: Optional[int] = Field(default=None, sa_column=Column(BigInteger()))
    protocol: Optional[str] = None
    bucket: Optional[str] = None
    store_id: str = Field(sa_column=Column(String, nullable=False))
    provider_upload_id: Optional[str] = None
    state: Optional[str] = None
    part_size: Optional[int] = Field(default=None, sa_column=Column(BigInteger()))
    part_count: Optional[int] = None
    idempotency_key: Optional[str] = None
    request_fingerprint: Optional[str] = None
    claimed_sha256: Optional[str] = None
    result_file_mfid: Optional[str] = None
    replace_file_mfid: Optional[str] = Field(default=None, index=True)
    replace_base_etag: Optional[str] = None
    storage_version: Optional[str] = Field(default=None, sa_column=Column("storage_generation", String))  # the column keeps its earlier name
    failure_code: Optional[str] = None
    lease_owner: Optional[str] = None
    version: Optional[int] = None
    part_manifest: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON().with_variant(JSONB(), "postgresql")))
    created_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    updated_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    lease_expires_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    cleanup_requested_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    claimed_crc32c: Optional[str] = None
    next_attempt_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    cleaned_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    part_signing_after: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    attempts: Optional[int] = None
