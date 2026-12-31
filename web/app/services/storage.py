"""S3-compatible storage (SeaweedFS in dev). Big files never pass through the API: the
browser posts them straight to the storage with a pre-signed form."""

import logging
from dataclasses import dataclass
from pathlib import Path

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError
from starlette.concurrency import run_in_threadpool

from app.config import Settings

log = logging.getLogger(__name__)


@dataclass
class PresignedPost:
    url: str
    fields: dict[str, str]


@dataclass
class ObjectInfo:
    size: int
    etag: str
    content_type: str


class Storage:
    def __init__(self, settings: Settings):
        self.bucket = settings.s3_bucket
        self.upload_ttl = settings.upload_url_ttl
        self.download_ttl = settings.download_url_ttl
        self.media_ttl = settings.media_url_ttl
        common = {
            "aws_access_key_id": settings.s3_access_key,
            "aws_secret_access_key": settings.s3_secret_key,
            "region_name": settings.s3_region,
            "config": Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        }
        self._client = boto3.client("s3", endpoint_url=settings.s3_endpoint, **common)
        # Pre-signed URLs are signed for the host the browser will talk to.
        public = settings.s3_public_endpoint or settings.s3_endpoint
        self._public = boto3.client("s3", endpoint_url=public, **common)

    # Pre-signing is local computation (no network), so it stays synchronous.
    def presign_post(self, key: str, content_type: str, max_size: int) -> PresignedPost:
        post = self._public.generate_presigned_post(
            Bucket=self.bucket,
            Key=key,
            Fields={"Content-Type": content_type},
            Conditions=[
                {"Content-Type": content_type},
                ["content-length-range", 1, max_size],
            ],
            ExpiresIn=self.upload_ttl,
        )
        return PresignedPost(url=post["url"], fields=post["fields"])

    def presign_get(self, key: str, filename: str) -> str:
        return self._public.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentDisposition": f'attachment; filename="{filename}"',
            },
            ExpiresIn=self.download_ttl,
        )

    def presign_media(self, key: str) -> str:
        """For an <audio> element: shown inline, valid for a whole editing session (each
        seek is a new range request on the same URL)."""
        return self._public.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=self.media_ttl
        )

    async def head(self, key: str) -> ObjectInfo | None:
        try:
            r = await run_in_threadpool(self._client.head_object, Bucket=self.bucket, Key=key)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise
        return ObjectInfo(
            size=r["ContentLength"],
            etag=r.get("ETag", "").strip('"'),
            content_type=r.get("ContentType", ""),
        )

    async def delete(self, *keys: str) -> None:
        if not keys:
            return
        objects = [{"Key": k} for k in keys]
        await run_in_threadpool(
            self._client.delete_objects, Bucket=self.bucket, Delete={"Objects": objects}
        )

    async def delete_prefix(self, prefix: str) -> None:
        """Every object under `prefix` (a project's reports, renders...)."""

        def run() -> None:
            pages = self._client.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=prefix
            )
            for page in pages:
                objects = [{"Key": o["Key"]} for o in page.get("Contents", [])]
                if objects:
                    self._client.delete_objects(Bucket=self.bucket, Delete={"Objects": objects})

        await run_in_threadpool(run)

    async def read(self, key: str) -> bytes | None:
        """A small object (a report), whole; None when it is not there."""
        try:
            r = await run_in_threadpool(self._client.get_object, Bucket=self.bucket, Key=key)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise
        return await run_in_threadpool(r["Body"].read)

    # --- synchronous, for the job workers ------------------------------------------------

    def download_to(self, key: str, path: Path) -> None:
        self._client.download_file(self.bucket, key, str(path))

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self._client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def upload_file(self, key: str, path: Path, content_type: str) -> None:
        """A big file (a video), in parts when it needs them."""
        self._client.upload_file(
            str(path), self.bucket, key, ExtraArgs={"ContentType": content_type}
        )

    def delete_others(self, prefix: str, keep: str) -> None:
        """Every object under `prefix` but `keep` (older previews)."""
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            keys = [o["Key"] for o in page.get("Contents", []) if o["Key"] != keep]
            if keys:
                self._client.delete_objects(
                    Bucket=self.bucket, Delete={"Objects": [{"Key": k} for k in keys]}
                )

    def delete_sync(self, *keys: str) -> None:
        if keys:
            self._client.delete_objects(
                Bucket=self.bucket, Delete={"Objects": [{"Key": k} for k in keys]}
            )

    async def ping(self) -> bool:
        try:
            await run_in_threadpool(self._client.head_bucket, Bucket=self.bucket)
        except Exception:  # noqa: BLE001  (any failure means "not reachable")
            return False
        return True

    def ensure_bucket(self) -> None:
        try:
            self._client.head_bucket(Bucket=self.bucket)
        except ClientError:
            self._client.create_bucket(Bucket=self.bucket)
            log.info("bucket %s created", self.bucket)
