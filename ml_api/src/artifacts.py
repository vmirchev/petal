"""Atomic local files, content digests, and optional S3-backed run storage."""
from contextlib import contextmanager
import fcntl
import hashlib
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import shutil
import tempfile
from urllib.parse import urlsplit


@contextmanager
def atomic_path(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        yield temporary
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_text(path, contents):
    with atomic_path(path) as temporary:
        temporary.write_text(contents, encoding="utf-8")


def write_json(path, data):
    write_text(path, json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def inventory(root):
    return {path.relative_to(root).as_posix(): digest(path)
            for path in sorted(root.rglob("*")) if path.is_file()}


@contextmanager
def exclusive(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError(f"Another process is using {path.parent}") from error
        yield


class ObjectStore:
    def __init__(self, uri, run_id):
        import boto3
        from botocore.config import Config

        url = urlsplit(uri)
        self.bucket = url.hostname
        self.prefix = "/".join(part for part in (url.path.strip("/"), "runs", run_id) if part)
        self.client = boto3.client("s3", config=Config(signature_version="s3v4", connect_timeout=10, read_timeout=60))

    def presign(self, operation, key, expires_in):
        return self.client.generate_presigned_url(operation, Params={"Bucket": self.bucket, "Key": f"{self.prefix}/{key}"},
                                                  ExpiresIn=expires_in)

    def put(self, source, key):
        self.client.upload_file(str(source), self.bucket, f"{self.prefix}/{key}")

    def get(self, destination, key, *, optional=False):
        from botocore.exceptions import ClientError

        try:
            with atomic_path(destination) as temporary:
                self.client.download_file(self.bucket, f"{self.prefix}/{key}", str(temporary))
        except ClientError as error:
            if optional and error.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise
        return True


class PresignedObjectStore:
    """Transfer only the objects and methods signed by the driver."""

    def __init__(self, downloads, uploads):
        self.downloads = downloads
        self.uploads = uploads

    @contextmanager
    def _request(self, method, urls, key, *, body=None, headers=None, optional=False):
        if key not in urls:
            raise RuntimeError(f"No signed {method} URL for {key}")
        url = urlsplit(urls[key])
        if url.scheme != "https" or not url.hostname or url.username is not None:
            raise RuntimeError(f"Invalid signed HTTPS URL for {key}")
        connection = HTTPSConnection(url.hostname, url.port, timeout=60)
        try:
            connection.request(method, f"{url.path}?{url.query}", body=body, headers=headers or {})
            with connection.getresponse() as response:
                if optional and response.status == 404:
                    yield None
                elif not 200 <= response.status < 300:
                    raise RuntimeError(f"Signed {method} for {key} returned HTTP {response.status}")
                else:
                    yield response
        except (OSError, HTTPException) as error:
            # HTTP exception text can contain the URL, which grants access until expiry.
            raise RuntimeError(f"Signed {method} for {key} failed ({type(error).__name__})") from None
        finally:
            connection.close()

    def put(self, source, key):
        with Path(source).open("rb") as handle:
            headers = {"Content-Length": str(os.fstat(handle.fileno()).st_size)}
            with self._request("PUT", self.uploads, key, body=handle, headers=headers):
                pass

    def get(self, destination, key, *, optional=False):
        with self._request("GET", self.downloads, key, optional=optional) as response:
            if response is None:
                return False
            with atomic_path(destination) as temporary:
                with temporary.open("wb") as handle:
                    shutil.copyfileobj(response, handle)
                length = response.getheader("Content-Length")
                if length is not None and temporary.stat().st_size != int(length):
                    raise RuntimeError(f"Incomplete signed download for {key}")
        return True
