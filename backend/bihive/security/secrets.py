"""Secret storage. Azure Key Vault in Azure, an encrypted file on a developer machine.

The database only ever holds a reference returned by `put`.
"""

import json
import os
import threading
from datetime import datetime
from functools import lru_cache

from cryptography.fernet import Fernet

from ..config import get_settings


class LocalSecrets:
    """Fernet-encrypted file next to a key file, both readable by the owner only."""

    def __init__(self, folder):
        self._lock = threading.Lock()
        self._file = folder / "secrets.enc"
        key_file = folder / "secrets.key"
        if not key_file.exists():
            self._write(key_file, Fernet.generate_key())
        self._fernet = Fernet(key_file.read_bytes())

    @staticmethod
    def _write(path, data: bytes):
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)

    def _load(self) -> dict:
        if not self._file.exists():
            return {}
        return json.loads(self._fernet.decrypt(self._file.read_bytes()))

    def put(self, name: str, value: str, expires_at: datetime | None = None) -> str:
        with self._lock:
            data = self._load()
            data[name] = value
            self._write(self._file, self._fernet.encrypt(json.dumps(data).encode()))
        return name

    def get(self, name: str) -> str:
        with self._lock:
            return self._load()[name]

    def delete(self, name: str) -> None:
        with self._lock:
            data = self._load()
            data.pop(name, None)
            self._write(self._file, self._fernet.encrypt(json.dumps(data).encode()))


class KeyVaultSecrets:
    """Reads the current version on every call, so a rotated secret needs no release."""

    def __init__(self, url: str):
        from azure.identity import DefaultAzureCredential
        from azure.keyvault.secrets import SecretClient

        self._client = SecretClient(vault_url=url, credential=DefaultAzureCredential())

    def put(self, name: str, value: str, expires_at: datetime | None = None) -> str:
        self._client.set_secret(name, value, expires_on=expires_at)
        return name

    def get(self, name: str) -> str:
        return self._client.get_secret(name).value

    def delete(self, name: str) -> None:
        self._client.begin_delete_secret(name)


@lru_cache
def secret_store():
    settings = get_settings()
    return KeyVaultSecrets(settings.key_vault_url) if settings.key_vault_url else LocalSecrets(settings.data_dir)
