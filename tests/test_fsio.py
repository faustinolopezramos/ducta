"""``ducta.fsio``: the one atomic-write implementation every package uses."""

from __future__ import annotations

import json

import pytest

from ducta import fsio


def test_a_write_creates_the_folder_and_leaves_no_temporary_file(tmp_path):
    target = tmp_path / "a" / "b" / "data.json"
    fsio.atomic_write_json(target, {"when": tmp_path, "n": 1})
    assert json.loads(target.read_text(encoding="utf-8")) == {"when": str(tmp_path), "n": 1}
    assert [p.name for p in target.parent.iterdir()] == ["data.json"]


def test_a_failed_write_keeps_the_old_file_and_removes_the_temporary_one(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    target.write_text("old", encoding="utf-8")

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(fsio.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        fsio.atomic_write_text(target, "new")
    assert target.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


def test_text_and_bytes_round_trip(tmp_path):
    fsio.atomic_write_bytes(tmp_path / "b.bin", b"\x00\x01")
    fsio.atomic_write_text(tmp_path / "t.txt", "ñandú")
    assert (tmp_path / "b.bin").read_bytes() == b"\x00\x01"
    assert (tmp_path / "t.txt").read_text(encoding="utf-8") == "ñandú"


def test_json_keeps_non_ascii_text_readable(tmp_path):
    fsio.atomic_write_json(tmp_path / "x.json", {"país": "España"})
    assert "España" in (tmp_path / "x.json").read_text(encoding="utf-8")
