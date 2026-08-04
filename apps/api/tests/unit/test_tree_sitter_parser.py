"""Unit tests for TreeSitterParser (Phase A3).

Covers: extension detection, top-level container chunking per language,
prelude accumulation (imports/constants), symbol-name extraction,
metadata shape, oversized chunks preserved verbatim, and token-counter
injection (no HF download in CI).

We do NOT cover every edge case of every grammar — tree-sitter's own
fixtures are the source of truth there. We cover the *contract* the
retrieval layer relies on.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable

import pytest

from app.adapters.knowledge.tree_sitter_parser import (
    EXTENSION_TO_GRAMMAR,
    TreeSitterParser,
)


# --------------------------------------------------------------------------
# Fixtures + helpers


def _word_counter(text: str) -> int:
    """Fast deterministic counter — same shape as ``tokenizer.py``'s
    bge-m3 counter, no network needed."""
    return len(text.split())


def _parser() -> TreeSitterParser:
    return TreeSitterParser(token_counter=_word_counter)


def _names(chunks: Iterable) -> list[str]:
    return [c.chunk_metadata["symbol_name"] for c in chunks]


def _kinds(chunks: Iterable) -> list[str]:
    return [c.chunk_metadata["symbol_kind"] for c in chunks]


# --------------------------------------------------------------------------
# Extension detection


def test_extension_table_covers_expected_languages():
    expected = {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java"}
    assert set(EXTENSION_TO_GRAMMAR.keys()) >= expected


def test_unsupported_extension_returns_empty_list():
    """Calling parse_file on an unknown extension must NOT raise — the
    import pipeline routes such files to MarkdownParser / MarkitdownParser
    instead, so the no-result contract here matters."""
    chunks = _parser().parse_file("/tmp/foo.unknown", "x = 1")
    assert chunks == []


def test_unsupported_extension_handles_uppercase():
    chunks = _parser().parse_file("/tmp/foo.PY.bak", "x = 1")
    assert chunks == []


def test_empty_file_returns_no_chunks():
    chunks = _parser().parse_file("/tmp/x.py", "")
    assert chunks == []
    chunks = _parser().parse_file("/tmp/x.py", "   \n\n  ")
    assert chunks == []


# --------------------------------------------------------------------------
# Python


def test_python_function_and_class_produce_two_chunks():
    src = (
        "def greet(name):\n"
        "    return f'hello {name}'\n"
        "\n"
        "class Greeter:\n"
        "    def shout(self, msg):\n"
        "        return msg.upper()\n"
    )
    chunks = _parser().parse_file("/tmp/greet.py", src)
    assert _kinds(chunks) == ["function_definition", "class_definition"]
    assert _names(chunks) == ["greet", "Greeter"]


def test_python_class_methods_are_not_split_separately():
    """Phase A3 minimal: the whole class (including methods) is one chunk.
    Method-level splitting is a future polish (see parser docstring)."""
    src = (
        "class Calc:\n"
        "    def add(self, a, b): return a + b\n"
        "    def sub(self, a, b): return a - b\n"
    )
    chunks = _parser().parse_file("/tmp/c.py", src)
    assert len(chunks) == 1
    assert chunks[0].chunk_metadata["symbol_kind"] == "class_definition"
    assert "add" in chunks[0].content_md and "sub" in chunks[0].content_md


def test_python_imports_collected_as_module_prelude():
    src = (
        "import os\n"
        "from pathlib import Path\n"
        "\n"
        "CONST = 42\n"
        "\n"
        "def main():\n"
        "    return CONST\n"
    )
    chunks = _parser().parse_file("/tmp/m.py", src)
    assert len(chunks) == 2
    assert chunks[0].chunk_metadata["symbol_kind"] == "prelude"
    assert "import os" in chunks[0].content_md
    assert "CONST" in chunks[0].content_md
    assert chunks[1].chunk_metadata["symbol_kind"] == "function_definition"
    assert chunks[1].chunk_metadata["symbol_name"] == "main"


def test_python_only_imports_one_prelude_chunk():
    src = "import os\nfrom sys import argv\n"
    chunks = _parser().parse_file("/tmp/i.py", src)
    assert len(chunks) == 1
    assert chunks[0].chunk_metadata["symbol_kind"] == "prelude"


def test_python_metadata_lines_are_one_indexed():
    src = (
        "def f():\n"
        "    return 1\n"
    )
    chunks = _parser().parse_file("/tmp/f.py", src)
    assert chunks[0].chunk_metadata["start_line"] == 1
    assert chunks[0].chunk_metadata["end_line"] == 2


# --------------------------------------------------------------------------
# TypeScript / TSX / JavaScript / JSX


def test_typescript_function_class_interface_three_chunks():
    src = (
        "function add(a: number, b: number) { return a + b; }\n"
        "class Counter { value = 0; }\n"
        "interface Greeter { greet(name: string): string; }\n"
    )
    chunks = _parser().parse_file("/tmp/x.ts", src)
    assert _kinds(chunks) == [
        "function_declaration",
        "class_declaration",
        "interface_declaration",
    ]
    assert _names(chunks) == ["add", "Counter", "Greeter"]


def test_typescript_handled_by_typescript_grammar():
    chunks = _parser().parse_file("/tmp/x.ts", "function f() { return 1; }")
    assert chunks[0].chunk_metadata["language"] == "typescript"


def test_tsx_handled_by_tsx_grammar():
    """TSX grammar must be used for .tsx (not the plain TS grammar —
    it doesn't understand JSX)."""
    chunks = _parser().parse_file("/tmp/C.tsx", "const C = () => <div/>")
    assert chunks[0].chunk_metadata["language"] == "tsx"


def test_javascript_function_and_class():
    src = "function hello() { return 'hi'; }\nclass A {}\n"
    chunks = _parser().parse_file("/tmp/x.js", src)
    assert _kinds(chunks) == ["function_declaration", "class_declaration"]


def test_jsx_routed_through_javascript_grammar():
    """tree-sitter-javascript parses JSX; we don't pull a separate JSX
    grammar. The language metadata still reads 'javascript' so the
    retriever doesn't get a phantom 'jsx' grammar."""
    chunks = _parser().parse_file("/tmp/C.jsx", "function C() { return <div/>; }")
    assert chunks[0].chunk_metadata["language"] == "javascript"


# --------------------------------------------------------------------------
# Go


def test_go_function_method_and_type_struct():
    src = (
        "package main\n"
        "\n"
        "func main() {}\n"
        "type Counter struct{ v int }\n"
        "func (c *Counter) Inc() { c.v++ }\n"
    )
    chunks = _parser().parse_file("/tmp/main.go", src)
    # We do NOT chunk the ``package main`` declaration — it's a
    # container-less top-level node that goes into the prelude.
    assert _kinds(chunks) == [
        "prelude",
        "function_declaration",
        "type_declaration",
        "method_declaration",
    ]
    assert "main" in _names(chunks)
    assert "Counter" in _names(chunks)


# --------------------------------------------------------------------------
# Rust


def test_rust_fn_struct_impl_trait_enum():
    src = (
        "pub fn main() {}\n"
        "pub struct S { v: i32 }\n"
        "impl S { pub fn new() -> Self { S { v: 0 } } }\n"
        "pub trait T { fn x(&self); }\n"
        "pub enum E { A, B }\n"
    )
    chunks = _parser().parse_file("/tmp/lib.rs", src)
    kinds = _kinds(chunks)
    assert kinds == [
        "function_item",
        "struct_item",
        "impl_item",
        "trait_item",
        "enum_item",
    ]


# --------------------------------------------------------------------------
# Java


def test_java_class_interface_enum():
    src = (
        "public class Foo { void m() {} }\n"
        "public interface Bar { void x(); }\n"
        "public enum Color { RED, GREEN }\n"
    )
    chunks = _parser().parse_file("/tmp/Foo.java", src)
    assert _kinds(chunks) == [
        "class_declaration",
        "interface_declaration",
        "enum_declaration",
    ]
    assert _names(chunks) == ["Foo", "Bar", "Color"]


# --------------------------------------------------------------------------
# Metadata contract — every chunk must carry the keys retrieval relies on


def test_chunk_metadata_has_required_keys():
    src = "def f():\n    return 1\n"
    chunks = _parser().parse_file("/tmp/f.py", src)
    md = chunks[0].chunk_metadata
    required = {"file_path", "language", "symbol_name", "symbol_kind", "start_line", "end_line"}
    assert required.issubset(md.keys()), f"missing keys: {required - md.keys()}"
    # Path is stored as POSIX, with leading slash preserved.
    assert md["file_path"] == "/tmp/f.py"
    assert md["language"] == "python"
    assert md["symbol_name"] == "f"
    assert md["symbol_kind"] == "function_definition"
    assert md["start_line"] == 1
    assert md["end_line"] == 2


def test_material_id_propagates():
    mid = uuid.uuid4()
    chunks = _parser().parse_file("/tmp/f.py", "def f():\n    return 1\n", material_id=mid)
    assert chunks[0].material_id == mid


def test_ordinals_continue_from_zero():
    src = "def a():\n    pass\ndef b():\n    pass\ndef c():\n    pass\n"
    chunks = _parser().parse_file("/tmp/x.py", src)
    assert [c.ordinal for c in chunks] == [0, 1, 2]


def test_token_count_uses_injected_counter():
    src = "def hello_world():\n    return 'hello'\n"
    chunks = _parser().parse_file("/tmp/f.py", src)
    # 4-word function: ['def', 'hello_world():', 'return', "'hello'"]
    assert chunks[0].token_count == 4


# --------------------------------------------------------------------------
# Edge cases


def test_oversized_function_is_not_silently_truncated():
    """A function larger than any reasonable token budget must still
    be emitted as one chunk with its full source — same contract as
    MarkdownParser (we never silently drop code)."""
    body = "\n".join(f"    x{i} = {i}" for i in range(200))  # ~200 lines
    src = f"def huge():\n{body}\n"
    chunks = _parser().parse_file("/tmp/big.py", src)
    assert len(chunks) == 1
    assert "x199 = 199" in chunks[0].content_md
    assert chunks[0].token_count > 100  # definitely > any sane budget


def test_anonymous_node_does_not_break_parsing():
    """If a node lacks an identifier child (rare but possible — e.g.
    a malformed AST node), we must fall back to a synthetic name
    rather than crash. ``_extract_symbol_name`` returns
    ``<anonymous {type}>`` so retrieval can still match on the type."""
    # We can't easily fabricate an AST node from source — instead we
    # exercise the helper directly.
    from app.adapters.knowledge.tree_sitter_parser import _extract_symbol_name
    # Build a tiny language-less scenario: pass a fake "node" with no
    # identifier children.
    class _FakeNode:
        type = "weird_block"
        children: list = []

    name = _extract_symbol_name(_FakeNode(), b"")
    assert name.startswith("<anonymous")
    assert "weird_block" in name


def test_malformed_source_does_not_raise():
    """tree-sitter is designed for partial / malformed input. We must
    not propagate parse errors; chunk what we can, drop nothing."""
    src = "def f(:\n    pass\n"  # syntax error
    chunks = _parser().parse_file("/tmp/bad.py", src)
    # We don't care how many chunks (depends on tree-sitter's recovery
    # strategy) — we only care that no exception escaped.
    assert isinstance(chunks, list)


def test_extension_lookup_is_case_insensitive():
    src = "def f():\n    pass\n"
    chunks_lower = _parser().parse_file("/tmp/x.py", src)
    chunks_upper = _parser().parse_file("/tmp/x.PY", src)
    assert len(chunks_lower) == len(chunks_upper) == 1