"""World archive storage backends (shared by the backup sidecar and the API).

Layout in the store:
    worlds/<server_id>/world.tar.gz       latest archive
    worlds/<server_id>/world.prev.tar.gz  previous archive (one-step rollback)

Backends:
    local  a directory (hostPath on the node) — for development on k3d/k3s
    gcs    a Google Cloud Storage bucket — credentials come from Application
           Default Credentials (GOOGLE_APPLICATION_CREDENTIALS key file, or the
           VM's attached service account via the metadata server)
"""
from __future__ import annotations

import os
import shutil
from typing import Protocol


def world_key(server_id: str) -> str:
    return f"worlds/{server_id}/world.tar.gz"


def prev_key(server_id: str) -> str:
    return f"worlds/{server_id}/world.prev.tar.gz"


class Store(Protocol):
    def exists(self, key: str) -> bool: ...
    def upload(self, local_path: str, key: str) -> None: ...
    def download(self, key: str, local_path: str) -> None: ...
    def copy(self, src: str, dst: str) -> None: ...
    def delete(self, key: str) -> None: ...


class LocalStore:
    def __init__(self, root: str):
        self.root = root

    def _path(self, key: str) -> str:
        return os.path.join(self.root, key)

    def exists(self, key: str) -> bool:
        return os.path.exists(self._path(key))

    def upload(self, local_path: str, key: str) -> None:
        dst = self._path(key)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".uploading"
        shutil.copyfile(local_path, tmp)
        os.replace(tmp, dst)  # atomic: readers never see a half-written archive

    def download(self, key: str, local_path: str) -> None:
        shutil.copyfile(self._path(key), local_path)

    def copy(self, src: str, dst: str) -> None:
        self.upload(self._path(src), dst)

    def delete(self, key: str) -> None:
        try:
            os.remove(self._path(key))
        except FileNotFoundError:
            pass


class GCSStore:
    def __init__(self, bucket: str):
        from google.cloud import storage  # imported lazily so local dev doesn't need it

        if not bucket:
            raise ValueError("GCS_BUCKET is required for the gcs backend")
        self._bucket = storage.Client().bucket(bucket)

    def exists(self, key: str) -> bool:
        return self._bucket.blob(key).exists()

    def upload(self, local_path: str, key: str) -> None:
        # GCS object writes are atomic; a failed upload leaves the old object intact.
        self._bucket.blob(key).upload_from_filename(local_path, content_type="application/gzip")

    def download(self, key: str, local_path: str) -> None:
        self._bucket.blob(key).download_to_filename(local_path)

    def copy(self, src: str, dst: str) -> None:
        self._bucket.copy_blob(self._bucket.blob(src), self._bucket, dst)

    def delete(self, key: str) -> None:
        from google.api_core.exceptions import NotFound

        try:
            self._bucket.blob(key).delete()
        except NotFound:
            pass


def from_env() -> Store:
    backend = os.environ.get("STORAGE_BACKEND", "local")
    if backend == "gcs":
        return GCSStore(os.environ.get("GCS_BUCKET", ""))
    if backend == "local":
        return LocalStore(os.environ.get("LOCAL_ARCHIVE_DIR", "/var/lib/mc-archive"))
    raise ValueError(f"unknown STORAGE_BACKEND {backend!r}")
