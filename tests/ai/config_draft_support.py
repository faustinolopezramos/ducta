"""Helpers shared by the tests that came from one module: test_ai_drafts_judged_by_check.py, test_ai_fix_catalog_entries.py, test_ai_quality_files.py, test_ai_stream_and_ml_notes.py, test_eval_config_cases.py."""

from pathlib import Path


def _project(tmp_path: Path) -> Path:
    (tmp_path / "ducta.yaml").write_text(
        "version: 2\nproject: p\npaths: {input: d, output: d}\nenvironments: {dev: {}}\n"
    )
    (tmp_path / "catalog.yaml").write_text(
        "# hand-written\n"
        "raw: {format: csv, path: d/raw.csv}\n"
        "clean:\n  format: parquet\n  path: ${paths.nope}/clean   # a typo\n"
    )
    (tmp_path / "pipelines").mkdir()
    (tmp_path / "pipelines" / "etl.yaml").write_text(
        "requires_dates: false\nnodes:\n  etl.clean:\n    run: src.m:clean\n"
        "    inputs: {orders: raw}\n    outputs: [clean]\n"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_text("def clean(orders):\n    return orders\n")
    return tmp_path


def _clean(tmp_path: Path) -> Path:
    root = _project(tmp_path)
    text = (root / "catalog.yaml").read_text().replace("${paths.nope}", "d")
    (root / "catalog.yaml").write_text(text)
    return root
