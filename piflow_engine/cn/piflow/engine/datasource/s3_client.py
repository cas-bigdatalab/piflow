from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator


class S3Error(RuntimeError):
    """Raised when an S3-compatible source operation fails."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class S3Client:
    endpoint: str
    access_key: str
    secret_key: str
    secure: bool = False

    def connect(self) -> Any:
        try:
            from minio import Minio

            return Minio(
                self.endpoint,
                access_key=self.access_key,
                secret_key=self.secret_key,
                secure=self.secure,
            )
        except Exception as exc:
            raise S3Error(f"s3 client initialization failed: {exc}") from exc

    def validate_connection(self, bucket: str, *, prefix: str = "") -> dict[str, Any]:
        client = self.connect()
        try:
            if not client.bucket_exists(bucket):
                raise S3Error(f"s3 bucket not found: {bucket}")

            iterator = client.list_objects(
                bucket,
                prefix=prefix,
                recursive=False,
            )
            next(iter(iterator), None)
        except S3Error:
            raise
        except Exception as exc:
            raise self._operation_error(
                f"failed to validate s3 bucket={bucket!r} prefix={prefix!r}",
                exc,
            ) from exc

        return {"bucket": bucket, "prefix": prefix}

    def list_objects(
        self,
        bucket: str,
        *,
        prefix: str = "",
        recursive: bool = False,
    ) -> Iterator[Any]:
        client = self.connect()

        def iterate() -> Iterator[Any]:
            try:
                yield from client.list_objects(
                    bucket,
                    prefix=prefix,
                    recursive=recursive,
                )
            except Exception as exc:
                raise self._operation_error(
                    f"failed to list s3 objects bucket={bucket!r} prefix={prefix!r}",
                    exc,
                ) from exc

        return iterate()

    def stat_object(self, bucket: str, object_key: str) -> Any:
        client = self.connect()
        try:
            return client.stat_object(bucket, object_key)
        except Exception as exc:
            raise self._operation_error(
                f"failed to stat s3 object bucket={bucket!r} key={object_key!r}",
                exc,
            ) from exc

    def download_object(
        self,
        bucket: str,
        object_key: str,
        target_path: str | Path,
    ) -> Path:
        target = Path(target_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        client = self.connect()
        try:
            client.fget_object(bucket, object_key, str(target))
        except Exception as exc:
            raise self._operation_error(
                f"failed to download s3 object bucket={bucket!r} key={object_key!r}",
                exc,
            ) from exc
        return target

    @staticmethod
    def _operation_error(message: str, exc: Exception) -> S3Error:
        code = getattr(exc, "code", None)
        if code:
            return S3Error(f"{message}: {exc}", code=str(code))
        return S3Error(f"{message}: {exc}")
