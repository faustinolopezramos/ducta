"""``S3StorageBackend`` against a fake boto3 client, and how the backend is chosen.

The local backend is in test_storage_base.py. A real S3 is not needed to pin what this
one sends: the bucket, the prefixed key, and which errors mean "not there".
"""

from __future__ import annotations

import io
import sys

import pytest

from ducta.core.storage.base import (
    LocalStorageBackend,
    S3StorageBackend,
    _build_storage_backend,
    get_storage_backend,
)


class _ClientError(Exception):
    def __init__(self, status=None, code=""):
        super().__init__(f"{status} {code}")
        self.response = {"ResponseMetadata": {"HTTPStatusCode": status}, "Error": {"Code": code}}


class _FakeS3:
    def __init__(self, head_error=None):
        self.objects = {}
        self.head_error = head_error

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[(Bucket, Key)] = (Body, ContentType)

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)][0])}

    def head_object(self, Bucket, Key):
        if self.head_error is not None:
            raise self.head_error
        if (Bucket, Key) not in self.objects:
            raise _ClientError(404, "404")

    def delete_object(self, Bucket, Key):
        self.objects.pop((Bucket, Key))


def _backend(prefix="/runs/", client=None):
    backend = S3StorageBackend(bucket="b", prefix=prefix)
    backend._client = client or _FakeS3()
    return backend


class TestObjects:
    def test_put_then_get_under_the_prefix(self):
        backend = _backend()
        uri = backend.put_object("/model.pkl", b"weights", content_type="application/x-pickle")
        assert uri == "s3://b/runs/model.pkl"
        assert backend._client.objects[("b", "runs/model.pkl")][1] == "application/x-pickle"
        assert backend.get_object("model.pkl") == b"weights"

    def test_no_prefix_keeps_the_key(self):
        assert _backend(prefix="").put_object("a/b", b"x") == "s3://b/a/b"

    def test_delete_says_whether_there_was_something(self):
        backend = _backend()
        backend.put_object("k", b"x")
        assert backend.delete_object("k") is True
        assert backend.exists("k") is False
        assert backend.delete_object("k") is False

    @pytest.mark.parametrize(
        "error", [_ClientError(None, "NoSuchKey"), _ClientError(None, "NotFound")]
    )
    def test_not_found_spellings_mean_absent(self, error):
        assert _backend(client=_FakeS3(head_error=error)).exists("k") is False

    def test_any_other_error_is_raised_not_read_as_absent(self):
        denied = _ClientError(403, "AccessDenied")
        with pytest.raises(_ClientError):
            _backend(client=_FakeS3(head_error=denied)).exists("k")


def test_without_boto3_the_error_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "boto3", None)  # `import boto3` now fails
    with pytest.raises(RuntimeError, match="pip install boto3"):
        S3StorageBackend(bucket="b")._get_client()


class TestChoosingTheBackend:
    def test_s3_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("DUCTA_STORAGE_BACKEND", "minio")
        monkeypatch.setenv("DUCTA_STORAGE_BUCKET", "artifacts")
        monkeypatch.setenv("DUCTA_STORAGE_PREFIX", "team")
        backend = _build_storage_backend(None)
        assert isinstance(backend, S3StorageBackend)
        assert (backend.bucket, backend.prefix) == ("artifacts", "team")

    def test_s3_without_a_bucket_uses_the_default_one(self, monkeypatch):
        monkeypatch.delenv("DUCTA_STORAGE_BUCKET", raising=False)
        assert _build_storage_backend("s3").bucket == "ducta-artifacts"

    def test_local_under_the_configured_path(self, monkeypatch, tmp_path):
        monkeypatch.setenv("DUCTA_STORAGE_PATH", str(tmp_path / "store"))
        backend = _build_storage_backend("local")
        assert isinstance(backend, LocalStorageBackend)
        assert backend.root_dir == (tmp_path / "store").resolve()

    def test_an_explicit_type_builds_a_new_backend_and_none_returns_the_shared_one(
        self, monkeypatch, tmp_path
    ):
        import ducta.core.storage.base as base

        monkeypatch.setattr(base, "_storage_instance", None)
        monkeypatch.setenv("DUCTA_STORAGE_PATH", str(tmp_path))
        monkeypatch.delenv("DUCTA_STORAGE_BACKEND", raising=False)
        shared = get_storage_backend()
        assert get_storage_backend() is shared
        assert get_storage_backend("local") is not shared
