"""Object storage abstraction. Keys are ALWAYS generated server-side as  ws/<workspace_id>/<kind>/<uuid><ext>  (never from user input).

LocalStorageBackend       development/test (a private directory outside source/executable paths)
S3CompatibleStorageBackend AWS S3 / Cloudflare R2 / Backblaze B2 / MinIO (boto3 imported lazily; a client can be injected)

Customer media is private: browsers get either authorized backend streaming or a short-lived signed URL that is bound to the
asset AND its workspace (saas/security.py sign_url_params). Buckets are never public.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, BinaryIO

from sqlalchemy.orm import Session

from .models import Asset
from .security import sign_url_params

KEY_RE = re.compile(r"^ws/[0-9a-f-]{36}/(video|thumbnail|narration|image|upload|working|metadata|character|captions|short|voice|footage|scenes)/[0-9a-f-]{36}\.(mp4|png|jpg|webp|wav|json|srt|mp3|mov|webm|mkv)$")
KINDS = ("video", "thumbnail", "narration", "image", "upload", "working", "metadata", "character", "captions", "short", "voice", "footage", "scenes")


def make_key(workspace_id: str, kind: str, ext: str) -> str:
    if kind not in KINDS:
        raise ValueError("unknown asset kind")
    key = f"ws/{workspace_id}/{kind}/{uuid.uuid4()}{ext}"
    if not KEY_RE.fullmatch(key):
        raise ValueError("invalid storage key")
    return key


def check_key(key: str, workspace_id: str | None = None) -> str:
    if not KEY_RE.fullmatch(key or ""):
        raise ValueError("invalid storage key")
    if workspace_id is not None and not key.startswith(f"ws/{workspace_id}/"):
        raise PermissionError("storage key belongs to another workspace")
    return key


class LocalStorageBackend:
    name = "local"

    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        check_key(key)
        p = (self.root / key).resolve()
        if not p.is_relative_to(self.root):
            raise PermissionError("path escapes storage root")
        return p

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(p)

    def put_file(self, key: str, src: Path, content_type: str) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, p)

    def open(self, key: str) -> BinaryIO:
        return self._path(key).open("rb")

    # multipart (2026-11-28, footage uploads): parts are kept beside the object until complete() joins them
    def _parts_dir(self, key: str, upload_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", upload_id or ""):
            raise PermissionError("invalid upload id")
        return self._path(key).with_name(self._path(key).name + f".{upload_id}.parts")

    def begin_multipart(self, key: str, content_type: str) -> str:
        upload_id = uuid.uuid4().hex
        self._parts_dir(key, upload_id).mkdir(parents=True, exist_ok=True)
        return upload_id

    def put_part(self, key: str, upload_id: str, n: int, data: bytes) -> str:
        d = self._parts_dir(key, upload_id)
        if not d.is_dir():
            raise PermissionError("unknown upload")
        (d / f"{int(n):05d}").write_bytes(data)
        return hashlib.md5(data).hexdigest()  # noqa: S324 - an etag, not security

    def complete_multipart(self, key: str, upload_id: str, parts: list[dict[str, Any]]) -> None:
        d = self._parts_dir(key, upload_id)
        p = self._path(key)
        tmp = p.with_suffix(p.suffix + ".part")
        with tmp.open("wb") as out:
            for part in sorted(parts, key=lambda x: int(x["n"])):
                with (d / f"{int(part['n']):05d}").open("rb") as fh:
                    shutil.copyfileobj(fh, out)
        tmp.replace(p)
        shutil.rmtree(d, ignore_errors=True)

    def abort_multipart(self, key: str, upload_id: str) -> None:
        shutil.rmtree(self._parts_dir(key, upload_id), ignore_errors=True)

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def delete_prefix(self, workspace_id: str) -> int:
        base = (self.root / "ws" / workspace_id).resolve()
        if not base.is_relative_to(self.root) or not re.fullmatch(r"[0-9a-f-]{36}", workspace_id):
            raise PermissionError("invalid workspace prefix")
        n = sum(1 for f in base.rglob("*") if f.is_file()) if base.exists() else 0
        shutil.rmtree(base, ignore_errors=True)
        return n

    def presigned_get(self, key: str, ttl: int, download_name: str | None = None) -> str | None:
        return None   # local backend streams through the authorized API instead


class S3CompatibleStorageBackend:
    name = "s3"

    def __init__(self, *, bucket: str, endpoint: str = "", region: str = "", access_key: str = "", secret_key: str = "", client: Any = None,
                 sse: str = "AES256", public_endpoint: str = "", presign_client: Any = None):
        if not bucket:
            raise ValueError("OBJECT_STORAGE_BUCKET is required")
        self.bucket, self.endpoint, self.region = bucket, endpoint, region
        self.sse = "" if (sse or "").lower() in ("", "none", "off") else sse
        if client is None or (presign_client is None and public_endpoint):
            import boto3  # noqa: PLC0415 - optional dependency, only for the S3 backend (requirements-saas.txt)
            from botocore.config import Config

            cfg = Config(signature_version="s3v4", s3={"addressing_style": "path" if endpoint else "auto"}, retries={"max_attempts": 3})
            make = lambda url: boto3.client("s3", endpoint_url=url or None, region_name=region or "us-east-1", config=cfg,  # noqa: E731
                                            aws_access_key_id=access_key or None, aws_secret_access_key=secret_key or None)
            client = client or make(endpoint)
            if presign_client is None and public_endpoint:   # presigned URLs must name the host the BROWSER can reach
                presign_client = make(public_endpoint)
        self.client = client
        self.presign_client = presign_client or client

    def _extra(self, content_type: str) -> dict[str, str]:
        return {"ContentType": content_type, **({"ServerSideEncryption": self.sse} if self.sse else {})}

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        check_key(key)
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, **self._extra(content_type))

    def put_file(self, key: str, src: Path, content_type: str) -> None:
        check_key(key)
        self.client.upload_file(str(src), self.bucket, key, ExtraArgs=self._extra(content_type))   # multipart above 8 MiB (boto3 default)

    def open(self, key: str) -> BinaryIO:
        check_key(key)
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"]

    def begin_multipart(self, key: str, content_type: str) -> str:
        check_key(key)
        return str(self.client.create_multipart_upload(Bucket=self.bucket, Key=key, **self._extra(content_type))["UploadId"])

    def put_part(self, key: str, upload_id: str, n: int, data: bytes) -> str:
        check_key(key)
        return str(self.client.upload_part(Bucket=self.bucket, Key=key, UploadId=upload_id, PartNumber=int(n), Body=data)["ETag"])

    def complete_multipart(self, key: str, upload_id: str, parts: list[dict[str, Any]]) -> None:
        check_key(key)
        self.client.complete_multipart_upload(Bucket=self.bucket, Key=key, UploadId=upload_id, MultipartUpload={
            "Parts": [{"PartNumber": int(p["n"]), "ETag": p["etag"]} for p in sorted(parts, key=lambda x: int(x["n"]))]})

    def abort_multipart(self, key: str, upload_id: str) -> None:
        check_key(key)
        try:
            self.client.abort_multipart_upload(Bucket=self.bucket, Key=key, UploadId=upload_id)
        except Exception:  # noqa: BLE001 - already completed or aborted
            pass

    def exists(self, key: str) -> bool:
        check_key(key)
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception:  # noqa: BLE001 - NoSuchKey / 404
            return False

    def delete(self, key: str) -> None:
        check_key(key)
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def delete_prefix(self, workspace_id: str) -> int:
        if not re.fullmatch(r"[0-9a-f-]{36}", workspace_id):
            raise PermissionError("invalid workspace prefix")
        n = 0
        token = None
        while True:
            kw = {"Bucket": self.bucket, "Prefix": f"ws/{workspace_id}/"}
            if token:
                kw["ContinuationToken"] = token
            res = self.client.list_objects_v2(**kw)
            keys = [{"Key": o["Key"]} for o in res.get("Contents", [])]
            if keys:
                self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": keys})
                n += len(keys)
            if not res.get("IsTruncated"):
                return n
            token = res.get("NextContinuationToken")

    def presigned_get(self, key: str, ttl: int, download_name: str | None = None) -> str:
        check_key(key)
        params = {"Bucket": self.bucket, "Key": key}
        if download_name:
            params["ResponseContentDisposition"] = attachment_header(download_name)
        return self.presign_client.generate_presigned_url("get_object", Params=params, ExpiresIn=int(ttl))

    def anonymous_url(self, key: str) -> str:
        if self.endpoint:
            return f"{self.endpoint.rstrip('/')}/{self.bucket}/{key}"
        return f"https://{self.bucket}.s3.{self.region or 'us-east-1'}.amazonaws.com/{key}"

    def assert_private(self, http_get: Any = None) -> None:
        """Startup refusal: write a canary object, then fetch it and list the bucket WITHOUT credentials. Anything other than a
        refusal (401/403) means the bucket is public and the platform must not start."""
        import uuid as _uuid

        if http_get is None:
            import httpx

            http_get = lambda url: httpx.get(url, timeout=10, follow_redirects=False).status_code  # noqa: E731
        key = f"ws/00000000-0000-0000-0000-000000000000/working/{_uuid.uuid4()}.json"
        self.put_bytes(key, b"{}", "application/json")
        try:
            obj_status = http_get(self.anonymous_url(key))
            list_status = http_get(self.anonymous_url("").rstrip("/") + "/" if self.endpoint else f"https://{self.bucket}.s3.amazonaws.com/")
        finally:
            self.delete(key)
        if obj_status not in (401, 403) or list_status not in (401, 403):
            raise RuntimeError("Refusing to start: the object storage bucket is publicly readable or listable")


def build_storage(settings: Any) -> Any:
    if settings.storage_backend == "s3":
        return S3CompatibleStorageBackend(bucket=settings.s3_bucket, endpoint=settings.s3_endpoint, region=settings.s3_region,
                                          access_key=settings.s3_access_key, secret_key=settings.s3_secret_key, sse=settings.s3_sse,
                                          public_endpoint=settings.s3_public_endpoint)
    root = settings.storage_local_root or str(Path(settings.work_root or ".") / "object-storage")
    return LocalStorageBackend(Path(root))


# ---------------------------------------------------------------- asset service (DB + storage, workspace-scoped)

def store_bytes(s: Session, storage: Any, *, workspace_id: str, kind: str, data: bytes, content_type: str, ext: str,
                video_id: str | None = None, original_name: str | None = None) -> Asset:
    key = make_key(workspace_id, kind, ext)
    storage.put_bytes(key, data, content_type)
    a = Asset(workspace_id=workspace_id, kind=kind, storage_key=key, content_type=content_type, size_bytes=len(data),
              sha256=hashlib.sha256(data).hexdigest(), video_id=video_id, original_name=original_name)
    s.add(a)
    s.flush()
    return a


def store_file(s: Session, storage: Any, *, workspace_id: str, kind: str, src: Path, content_type: str, ext: str, video_id: str | None = None) -> Asset:
    key = make_key(workspace_id, kind, ext)
    h = hashlib.sha256()
    with Path(src).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    storage.put_file(key, Path(src), content_type)
    a = Asset(workspace_id=workspace_id, kind=kind, storage_key=key, content_type=content_type, size_bytes=Path(src).stat().st_size,
              sha256=h.hexdigest(), video_id=video_id)
    s.add(a)
    s.flush()
    return a


def safe_download_name(name: str | None) -> str:
    """Filename for a 'Save as' download: ASCII letters, digits, dot, dash and underscore only (no paths, quotes or header tricks)."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name or "").strip("-._")[:100] or "facefree"


def attachment_header(name: str | None) -> str:
    return f'attachment; filename="{safe_download_name(name)}"'


def signed_url(settings: Any, storage: Any, asset: Asset, *, now: float | None = None, download_name: str | None = None) -> str:
    """Short-lived URL. S3: provider presigned URL (key includes the workspace prefix). Local: API URL with an HMAC bound to
    the asset AND workspace; the download endpoint re-checks both against the database. download_name makes the browser save
    the file instead of playing it; it only changes the filename, so it is not part of the signature."""
    ttl = int(settings.signed_url_ttl_seconds)
    check_key(asset.storage_key, asset.workspace_id)
    url = storage.presigned_get(asset.storage_key, ttl, download_name) if download_name else storage.presigned_get(asset.storage_key, ttl)
    if url:
        return url
    exp = int((now if now is not None else time.time()) + ttl)
    sig = sign_url_params(settings.signing_secret, asset_id=asset.id, workspace_id=asset.workspace_id, expires=exp)
    dl = f"&dl={safe_download_name(download_name)}" if download_name else ""
    return f"/api/files/{asset.id}?ws={asset.workspace_id}&exp={exp}&sig={sig}{dl}"


def storage_bytes_for(s: Session, workspace_id: str) -> int:
    from sqlalchemy import func, select

    return int(s.scalar(select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(Asset.workspace_id == workspace_id, Asset.deleted_at.is_(None))) or 0)
