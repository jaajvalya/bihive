"""Export files: Azure Blob Storage in Azure, a private folder on a developer machine."""

from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path

from .config import get_settings


class LocalStorage:
    def __init__(self, folder: Path):
        self._folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        path = (self._folder / key).resolve()
        if not path.is_relative_to(self._folder.resolve()):
            raise ValueError("Invalid storage key")
        return path

    def put(self, key: str, source: Path) -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())

    def stream(self, key: str) -> Iterator[bytes]:
        with self._path(key).open("rb") as handle:
            while chunk := handle.read(1 << 20):
                yield chunk

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


class BlobStorage:
    def __init__(self, account_url: str, container: str):
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient

        self._container = BlobServiceClient(account_url, credential=DefaultAzureCredential()).get_container_client(container)

    def put(self, key: str, source: Path) -> None:
        with source.open("rb") as handle:
            self._container.upload_blob(key, handle, overwrite=True)

    def stream(self, key: str) -> Iterator[bytes]:
        yield from self._container.download_blob(key).chunks()

    def delete(self, key: str) -> None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            self._container.delete_blob(key)
        except ResourceNotFoundError:
            return


@lru_cache
def storage(kind: str = "exports"):
    settings = get_settings()
    if settings.blob_account_url:
        container = settings.blob_container if kind == "exports" else settings.audit_container
        return BlobStorage(settings.blob_account_url, container)
    return LocalStorage(settings.data_dir / kind)
