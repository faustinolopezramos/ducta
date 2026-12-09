"""Ducta's single palette: the UI theme feeds the docs and stays legible.

``docs/_theme/ducta-theme.css`` (a copy of ducta-server's web app theme) is the source
of the docs' colours, read through ``docs/_palette.py``. These tests pin that wiring and the
contrast floors the palette promises, so a colour change that breaks either
fails here instead of in a reader's eyes.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
THEME = DOCS / "_theme"


def _load(name: str):
    if str(DOCS) not in sys.path:
        sys.path.insert(0, str(DOCS))
    spec = importlib.util.spec_from_file_location(name, DOCS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


palette = _load("_palette")
LIGHT, DARK = palette.read_tokens()


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    channels = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@pytest.mark.parametrize("tokens", [LIGHT, DARK], ids=["light", "dark"])
def test_every_furo_variable_resolves_from_the_ui_theme(tokens):
    furo = palette.furo_palette(tokens)
    for furo_name, token in palette.FURO_MAP.items():
        assert furo[furo_name] == tokens[token]


def test_dark_overrides_light_where_the_theme_says_so():
    assert LIGHT["--primary"] == "#00738A"
    assert DARK["--primary"] != LIGHT["--primary"]
    assert DARK["--warning-strong"] == DARK["--warning"]


def test_a_missing_token_fails_the_docs_build_loudly():
    tokens = dict(LIGHT)
    del tokens["--brand"]
    with pytest.raises(ValueError, match="--brand"):
        palette.furo_palette(tokens)


def test_tokens_css_does_not_override_per_theme_values():
    # tokens.css loads after ducta-theme.css and its :root block has the same
    # specificity as [data-theme="dark"]; a literal here once forced the
    # light-mode brown onto dark mode (2.6:1).
    root = (THEME / "tokens.css").read_text(encoding="utf-8")
    for token in ("--warning-strong", "--primary", "--danger", "--brand"):
        assert f"\n  {token}:" not in root, f"{token} must only be set in ducta-theme.css"


# (foreground, background, minimum): text 4.5:1, large/graphic 3:1 (WCAG 2.1).
TEXT_PAIRS = [
    ("--text", "--bg", 4.5),
    ("--text-muted", "--surface", 4.5),
    ("--text-dim", "--surface", 4.5),
    ("--primary", "--surface", 4.5),
    ("--primary-foreground", "--primary", 4.5),
    ("--brand-strong", "--surface", 4.5),
    ("--brand-ink", "--brand", 4.5),
    ("--success", "--surface", 4.5),
    ("--warning-strong", "--surface", 4.5),
    ("--danger", "--surface", 4.5),
    ("--danger-foreground", "--danger", 4.5),
    ("--text", "--code-bg", 4.5),
]


@pytest.mark.parametrize("tokens", [LIGHT, DARK], ids=["light", "dark"])
@pytest.mark.parametrize(
    ("fg", "bg", "minimum"), TEXT_PAIRS, ids=[f"{f} on {b}" for f, b, _ in TEXT_PAIRS]
)
def test_palette_text_contrast(tokens, fg, bg, minimum):
    ratio = contrast(tokens[fg], tokens[bg])
    assert ratio >= minimum, f"{fg} {tokens[fg]} on {bg} {tokens[bg]} = {ratio:.2f}:1"


def test_code_highlighting_uses_the_palette():
    pytest.importorskip("pygments")
    styles = _load("_pygments_ducta")
    assert styles.DuctaLight.background_color == LIGHT["--code-bg"]
    assert styles.DuctaDark.background_color == DARK["--code-bg"]
    for style, tokens in ((styles.DuctaLight, LIGHT), (styles.DuctaDark, DARK)):
        for value in style.styles.values():
            for color in (part for part in value.split() if part.startswith("#")):
                assert contrast(color, tokens["--code-bg"]) >= 4.5, (style.name, color)
