"""Truy cập lakehouse trên MinIO: bảng Delta (deltalake) và đối tượng JSON (pyarrow S3FileSystem).

Chỉ một tiến trình pipeline ghi, các bước bọc trong khóa tiến trình -> dùng AWS_S3_ALLOW_UNSAFE_RENAME (không cần DynamoDB lock).
"""
from __future__ import annotations

import json
import warnings
from functools import lru_cache
from urllib.parse import urlparse

import pyarrow as pa
import pyarrow.fs as pafs
from deltalake import DeltaTable, write_deltalake

from ..common.settings import env

BUCKET = "lake"
# deltalake 1.7: engine pyarrow của to_pyarrow_table bị đánh dấu deprecated (vẫn chạy; đã ghim deltalake<2)
warnings.filterwarnings("ignore", category=DeprecationWarning, module="deltalake")


@lru_cache
def storage_options() -> dict[str, str]:
    return {
        "AWS_ENDPOINT_URL": env("S3_ENDPOINT", "http://minio:9000"),
        "AWS_ACCESS_KEY_ID": env("S3_ACCESS_KEY"),
        "AWS_SECRET_ACCESS_KEY": env("S3_SECRET_KEY"),
        "AWS_REGION": "us-east-1",
        "AWS_ALLOW_HTTP": "true",
        "AWS_S3_ALLOW_UNSAFE_RENAME": "true",
    }


@lru_cache
def fs() -> pafs.S3FileSystem:
    u = urlparse(env("S3_ENDPOINT", "http://minio:9000"))
    return pafs.S3FileSystem(
        endpoint_override=u.netloc, scheme=u.scheme,
        access_key=env("S3_ACCESS_KEY"), secret_key=env("S3_SECRET_KEY"), region="us-east-1",
    )


def uri(path: str) -> str:
    return f"s3://{BUCKET}/{path}"


# ------------------------------------------------------------------ Delta
def exists(path: str) -> bool:
    return DeltaTable.is_deltatable(uri(path), storage_options=storage_options())


def table(path: str, version: int | None = None) -> DeltaTable | None:
    if not exists(path):
        return None
    return DeltaTable(uri(path), version=version, storage_options=storage_options())


def version(path: str) -> int | None:
    t = table(path)
    return None if t is None else t.version()


def read(path: str, version: int | None = None) -> pa.Table | None:
    t = table(path, version)
    if t is None:
        return None
    return t.to_pyarrow_table() if hasattr(t, "to_pyarrow_table") else t.to_pyarrow_dataset().to_table()


def write(path: str, data: pa.Table, mode: str) -> int:
    """Ghi (append|overwrite), trả về version mới."""
    write_deltalake(uri(path), data, mode=mode, storage_options=storage_options(),
                    schema_mode="overwrite" if mode == "overwrite" else None)
    return version(path)  # type: ignore[return-value]


# ------------------------------------------------------------------ JSON
def put_json(key: str, obj) -> None:
    with fs().open_output_stream(f"{BUCKET}/{key}") as f:
        f.write(json.dumps(obj, ensure_ascii=False, default=str, indent=1).encode("utf-8"))


def get_json(key: str):
    try:
        with fs().open_input_stream(f"{BUCKET}/{key}") as f:
            return json.loads(f.read().decode("utf-8"))
    except (FileNotFoundError, OSError):
        return None


def list_keys(prefix: str) -> list[str]:
    """Liệt kê khóa (không gồm tên bucket) dưới prefix, sắp tăng dần."""
    sel = pafs.FileSelector(f"{BUCKET}/{prefix}", recursive=True, allow_not_found=True)
    infos = fs().get_file_info(sel)
    return sorted(i.path[len(BUCKET) + 1:] for i in infos if i.type == pafs.FileType.File)
