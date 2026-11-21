"""Pygments styles for the docs' code blocks, in Ducta's own palette.

Colours come from the UI theme (via ``_palette.read_tokens``), like the rest
of the docs: petrol for keywords and keys, melon for strings, green for
numbers, the muted ink for comments. tests/test_docs_palette.py checks
every colour clears 4.5:1 on the code ground. Referenced from conf.py as
``_pygments_ducta.DuctaLight`` / ``_pygments_ducta.DuctaDark``.
"""

from __future__ import annotations

from _palette import read_tokens
from pygments.style import Style
from pygments.token import (
    Comment,
    Error,
    Generic,
    Keyword,
    Name,
    Number,
    Operator,
    Punctuation,
    String,
    Text,
    Token,
)

_LIGHT, _DARK = read_tokens()


def _styles(t: dict[str, str]) -> dict:
    return {
        Token: t["--text"],
        Text: t["--text"],
        Comment: f"italic {t['--text-muted']}",
        Keyword: f"bold {t['--primary']}",
        Keyword.Constant: t["--primary"],
        Name.Tag: t["--primary"],  # YAML / TOML keys, HTML tags
        Name.Attribute: t["--primary"],
        Name.Builtin: t["--primary"],
        Name.Decorator: t["--brand-strong"],
        Name.Function: t["--text"],
        Name.Class: f"bold {t['--text']}",
        String: t["--brand-strong"],
        String.Escape: f"bold {t['--brand-strong']}",
        Number: t["--success"],
        Operator: t["--text-muted"],
        Operator.Word: f"bold {t['--primary']}",
        Punctuation: t["--text-muted"],
        Generic.Prompt: f"bold {t['--text-muted']}",  # the `$` of shell sessions
        Generic.Output: t["--text-muted"],
        Generic.Inserted: t["--success"],
        Generic.Deleted: t["--danger"],
        Generic.Heading: f"bold {t['--text']}",
        Generic.Subheading: f"bold {t['--primary']}",
        Generic.Emph: "italic",
        Generic.Strong: "bold",
        Error: t["--danger"],
    }


class DuctaLight(Style):
    name = "ducta-light"
    background_color = _LIGHT["--code-bg"]
    highlight_color = _LIGHT["--border"]
    styles = _styles(_LIGHT)


class DuctaDark(Style):
    name = "ducta-dark"
    background_color = _DARK["--code-bg"]
    highlight_color = _DARK["--border"]
    styles = _styles(_DARK)
