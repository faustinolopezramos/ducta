"""A catalog dataset from a notebook or a script, outside a run (``ducta.read_dataset``)."""

from __future__ import annotations

from typing import Any, Optional


def read_dataset(
    name: str,
    *,
    env: Optional[str] = None,
    path: Optional[Any] = None,
    as_pandas: bool = False,
) -> Any:
    """A catalog dataset, read the way a node reads it (format, options, filters).

    The project is found as the CLI finds it (the current directory, or ``path``) with
    ``env``'s overrides applied. The frame comes from the dataset's engine (Spark or
    pandas); ``as_pandas=True`` converts a Spark one, which collects it to this machine.
    """
    from ducta.gate.input import InputLoader
    from ducta.setting.project.loader import load_project

    context = load_project(path, env)
    catalog = getattr(context, "input_config", None) or {}
    if name not in catalog:
        raise KeyError(
            f"No dataset '{name}' in the catalog (datasets: {', '.join(sorted(catalog))})"
        )
    frame = InputLoader(context)._load_single_dataset(name)
    if as_pandas and hasattr(frame, "toPandas"):
        return frame.toPandas()
    return frame
