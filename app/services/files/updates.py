from fastapi import HTTPException

from app.models.datasets import is_store_type, stored_backend
from app.models.multipart import checked_filename
from app.tables import AssociatedFile
from app.services.resources.queries import file_named

# A change to any of these means different content; to the location, a different object.
CONTENT_FIELDS = ("size", "sha256_hash", "storage_path", "storage_backend")
LOCATION_FIELDS = ("storage_path", "storage_backend")


def apply_file_update(session, file: AssociatedFile, changed: dict) -> None:
    """Apply a PATCH to a file record, or raise. A stored file's content, size, hash, location and
    storage_backend come from its upload and its store and cannot be edited, though it can be renamed
    under the upload filename rules; a catalog-only record's filename is its identity, and the rest is
    free text. A record never moves between stored and catalog-only."""
    def differs(name):
        return name in changed and changed[name] != getattr(file, name)

    if "storage_backend" in changed:
        if file.is_stored:
            if changed.pop("storage_backend") not in (file.storage_backend, stored_backend(file.store_id)):
                raise HTTPException(status_code=409, detail={"code": "storage_backend_class_change", "message": "A stored file's storage_backend comes from its store"})
        elif differs("storage_backend") and is_store_type(changed["storage_backend"]):
            raise HTTPException(status_code=409, detail={"code": "storage_backend_class_change", "message": "A catalog-only file cannot become stored; upload it instead"})
    if differs("filename"):
        if not file.is_stored:
            raise HTTPException(status_code=409, detail={"code": "filename_immutable", "message": "The filename of a catalog-only file is its identity and cannot change"})
        try:
            checked_filename(changed["filename"])
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        taken = file_named(session, file.dataset_id, changed["filename"])
        if taken is not None:
            raise HTTPException(status_code=409, detail={"code": "filename_exists", "file_mfid": taken.mfid, "message": "Filename already exists"})
    if file.is_stored:
        path = changed.get("storage_path", file.storage_path)
        if (file.storage_version is not None and path is None) or (differs("storage_path") and path is not None):
            raise HTTPException(status_code=422, detail="storage_path of a stored file is set by its upload")
        if differs("size") or differs("sha256_hash"):
            raise HTTPException(status_code=422, detail="size and sha256_hash of a stored file come from its content")
    if any(differs(name) for name in CONTENT_FIELDS):
        file.sha256_verified_at = None
        file.storage_crc32c = None
    if any(differs(name) for name in LOCATION_FIELDS):
        file.storage_version = None
    for field, value in changed.items():
        setattr(file, field, value)
