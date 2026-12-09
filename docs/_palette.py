"""Ducta's palette for the docs, read from the theme file.

``docs/_theme/ducta-theme.css`` holds Ducta's colours: a copy of the web app's
theme (ducta-server's ``ui/src/theme/ducta-theme.css``) since the web app moved to
ducta-server in 0.4.0; copy it again when the brand changes there. This module reads its two blocks (``:root`` for light,
``[data-theme="dark"]`` for dark) and maps them onto Furo's CSS variables, so
the documentation can never drift from the UI: change a colour there and the
next docs build picks it up.

Only literal values (hex / rgba) are read; a token defined with ``var()`` in
the CSS is not resolvable here and is reported as missing.
"""

from __future__ import annotations

import pathlib
import re

THEME_CSS = pathlib.Path(__file__).resolve().parent / "_theme" / "ducta-theme.css"

_DECL = re.compile(r"(--[\w-]+)\s*:\s*([^;]+);")
_LITERAL = re.compile(r"^(#[0-9A-Fa-f]{3,8}|rgba?\([^)]*\))$")

# Furo variable -> Ducta token. One table for both themes: the CSS already
# holds the per-theme values, so the mapping itself never changes.
FURO_MAP: dict[str, str] = {
    "color-code-background": "--code-bg",
    "color-code-foreground": "--text",
    "color-brand-primary": "--primary",
    "color-brand-content": "--primary",
    "color-brand-visited": "--primary",
    "color-background-primary": "--surface",
    "color-background-secondary": "--bg",
    "color-background-hover": "--surface-elevated",
    "color-background-border": "--border",
    "color-foreground-primary": "--text",
    "color-foreground-secondary": "--text-muted",
    "color-foreground-muted": "--text-dim",
    "color-foreground-border": "--border-hover",
    # Sidebar & navigation
    "color-sidebar-background": "--bg",
    "color-sidebar-background-border": "--border",
    "color-sidebar-brand-text": "--text",
    "color-sidebar-caption-text": "--text-muted",
    "color-sidebar-link-text": "--text-muted",
    "color-sidebar-link-text--top-level": "--primary",
    "color-sidebar-item-background": "--bg",
    "color-sidebar-item-background--hover": "--border",
    "color-sidebar-item-background--current": "--border",
    "color-sidebar-search-text": "--text",
    "color-sidebar-search-background": "--surface",
    "color-sidebar-search-background--focus": "--surface",
    "color-sidebar-search-border": "--border",
    "color-sidebar-search-icon": "--text-muted",
    "color-toc-background": "--surface",
    "color-toc-title-text": "--text-dim",
    "color-toc-item-text": "--text-muted",
    "color-toc-item-text--hover": "--text",
    "color-toc-item-text--active": "--primary",
    # Admonitions: note is information (petrol), the rest are states.
    "color-admonition-title--note": "--primary",
    "color-admonition-title--tip": "--success",
    "color-admonition-title--important": "--success",
    "color-admonition-title--warning": "--warning-strong",
    "color-admonition-title--caution": "--warning-strong",
    "color-admonition-title--attention": "--warning-strong",
    "color-admonition-title--danger": "--danger",
    "color-admonition-title--error": "--danger",
    # Ducta's own tokens, used by docs/_static/custom.css
    "ducta-accent": "--primary",
    "ducta-brand": "--brand",
    "ducta-brand-strong": "--brand-strong",
    "ducta-brand-ink": "--brand-ink",
}


def _block(css: str, selector: str) -> str:
    """Body of the first ``selector { ... }`` rule (the theme has no nesting)."""
    match = re.search(re.escape(selector) + r"\s*\{(.*?)\n\}", css, re.DOTALL)
    if not match:
        raise ValueError(f"{THEME_CSS.name}: no `{selector}` block found")
    return re.sub(r"/\*.*?\*/", "", match.group(1), flags=re.DOTALL)


def read_tokens(css_path: pathlib.Path = THEME_CSS) -> tuple[dict[str, str], dict[str, str]]:
    """Literal tokens of the light and dark themes. Dark inherits light."""
    css = css_path.read_text(encoding="utf-8")

    def literals(body: str) -> dict[str, str]:
        found = {name: value.strip() for name, value in _DECL.findall(body)}
        return {name: value for name, value in found.items() if _LITERAL.match(value)}

    light = literals(_block(css, ":root"))
    dark = {**light, **literals(_block(css, '[data-theme="dark"]'))}
    return light, dark


def furo_palette(tokens: dict[str, str]) -> dict[str, str]:
    """Furo CSS variables for one theme; fails loudly if a token is missing."""
    missing = sorted({token for token in FURO_MAP.values() if token not in tokens})
    if missing:
        raise ValueError(
            f"{THEME_CSS.name} lacks literal values for: {', '.join(missing)} "
            "(the docs read their colours from it; see docs/_palette.py)"
        )
    palette = {furo: tokens[token] for furo, token in FURO_MAP.items()}
    palette["color-sidebar-item-expander-background"] = "transparent"
    return palette
