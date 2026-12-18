"""Tests for Plugin._parse_page_meta (no Indigo runtime needed)."""
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "Domio.indigoPlugin" / "Contents" / "Server Plugin"))

# Minimal fake: only what importing plugin.py touches. Any other attribute
# access raises AttributeError, so unexpected use fails loudly.
_fake_indigo = types.ModuleType("indigo")
_fake_indigo.PluginBase = type("PluginBase", (), {})
sys.modules.setdefault("indigo", _fake_indigo)

from plugin import Plugin  # noqa: E402


def parse(tmp_path, html):
    path = tmp_path / "page.html"
    path.write_text(html, encoding="utf-8")
    return Plugin._parse_page_meta(object(), str(path))


def meta(name, value):
    return f'<meta name="indigo-page-{name}" content="{value}">'


def test_ampersand_entity_is_unescaped(tmp_path):
    assert parse(tmp_path, meta("name", "Lights &amp; Switches")) == {"name": "Lights & Switches"}


@pytest.mark.parametrize("raw,expected", [
    ("Say &quot;hi&quot;", 'Say "hi"'),
    ("It&#39;s on", "It's on"),
    ("a &lt; b", "a < b"),
])
def test_other_entities_are_unescaped(tmp_path, raw, expected):
    assert parse(tmp_path, meta("description", raw)) == {"description": expected}


def test_plain_title_unchanged(tmp_path):
    assert parse(tmp_path, meta("name", "Heating")) == {"name": "Heating"}


def test_all_indigo_page_values_unescaped(tmp_path):
    html = meta("name", "A &amp; B") + meta("icon", "doc") + meta("description", "C &amp; D")
    assert parse(tmp_path, html) == {"name": "A & B", "icon": "doc", "description": "C & D"}


def test_no_meta_tags_returns_empty_dict(tmp_path):
    assert parse(tmp_path, "<html><head><title>x</title></head></html>") == {}


def test_meta_beyond_4kb_is_not_read(tmp_path):
    assert parse(tmp_path, " " * 4096 + meta("name", "Late")) == {}
