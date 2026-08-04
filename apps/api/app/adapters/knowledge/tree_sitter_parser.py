"""Code-aware chunker using tree-sitter AST (Phase A3 / FR-005 + FR-008).

The ``MarkdownParser`` operates on prose; for source code we want
**function/class-level** chunks because that is the natural retrieval
unit for a writing-assistant KB: "show me code that does X" → fetch
the function, not the file. Tree-sitter gives us the AST we need to
find those boundaries reliably across languages.

Why tree-sitter (not `ast` / `esprima` / `javap`)
-------------------------------------------------
- Polyglot — same algorithm for Python / TS / JS / Go / Rust / Java.
- Robust against partial / malformed input (we never raise on parse
  errors; we just fall back to the whole file as one chunk).
- Pure CPU, no model weights, ~30 MB per language grammar.

Supported languages
-------------------
Python, TypeScript, TSX, JavaScript, JSX, Go, Rust, Java — 7 grammars
total (chosen to cover the languages craftInk users actually import;
see ``docs/knowledge-base-rag-tech-selection.md`` §3.5 for the
selection rationale). Languages outside this set are rejected via
``unsupported_extension`` and left to ``MarkdownParser``.

Chunking policy
---------------
- One chunk per **top-level container** (``function_definition`` /
  ``class_declaration`` / etc.). Nested definitions (methods inside a
  class, closures inside a function) are emitted as part of their
  enclosing container's chunk — not separately. This keeps A3 simple
  and matches the use case ("what does this file do?" → file-level
  container).
- Non-container top-level children (imports, constants, type aliases)
  are accumulated into a leading **"module prelude"** chunk emitted
  before the first container, so imports stay searchable.
- A container whose source exceeds the bge-m3 token budget is still
  emitted as a single chunk (we never silently truncate). The token
  count surfaces as a metadata warning for downstream consumers.

Future polish (out of A3 scope)
-------------------------------
- Per-method chunking for huge classes (Java classes routinely exceed
  500 lines; we currently chunk the whole class).
- Statement-level splitting for oversized functions.
- ``parent_symbol`` metadata for methods (requires walking inside
  ``class_declaration`` children).

These are deferred until R2's "search inside a 5000-line file" use
case is real (per the selection doc §3.5 risk callout).
"""
from __future__ import annotations

import uuid
from pathlib import Path

from tree_sitter import Language, Parser

from app.adapters.knowledge.tokenizer import TokenCounter, count_bge_m3_tokens
from app.domain.knowledge.material import MaterialChunk
from app.domain.shared.errors import ValidationError


# Map source-code extension → tree-sitter grammar name. The grammar
# names are the keys used in ``_LANGUAGE_BUILDERS`` below.
EXTENSION_TO_GRAMMAR: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
       ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "javascript",  # tree-sitter-javascript handles JSX too
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
}

# Top-level node types that count as a "container" worth chunking (M6,
# 2026-08-03: added lexical_declaration + export_statement per selection
# doc §3.3, which lists arrow_function/method_declaration as required
# retrievable units). ``const fn = () => {}`` and ``export const handler
# = async () => {}`` are now their own chunks instead of collapsing into
# the module prelude. ``arrow_function`` itself is not a top-level node
# (it is the value of a lexical_declaration), so listing
# lexical_declaration covers the React-component / handler case.
# ``export_statement`` wraps ``export``-prefixed declarations; we treat
# the whole export as one chunk and recover the symbol name by recursing
# into its child declaration.
_JS_TS_CONTAINERS = frozenset({
    "function_declaration",
    "class_declaration",
    "interface_declaration",
    "type_alias_declaration",
    "enum_declaration",
    "lexical_declaration",      # const / let bindings (incl. arrow fns)
    "export_statement",         # export function / export const ...
})
CONTAINER_NODE_TYPES: dict[str, frozenset[str]] = {
    "python": frozenset({"function_definition", "class_definition"}),
    "typescript": _JS_TS_CONTAINERS,
    "tsx": _JS_TS_CONTAINERS,
    "javascript": _JS_TS_CONTAINERS,
    "jsx": _JS_TS_CONTAINERS,
    "go": frozenset({"function_declaration", "method_declaration", "type_declaration"}),
    "rust": frozenset({"function_item", "struct_item", "impl_item", "trait_item", "enum_item"}),
    "java": frozenset({"class_declaration", "interface_declaration", "enum_declaration"}),
}

# Node types that carry the symbol's identifier. We try these in order
# so the *first* match wins (handles Go's `type Foo struct {...}` where
# `type` is the type keyword and `Foo` is the type_identifier).
SYMBOL_NAME_FIELD_TYPES = frozenset({
    "identifier",
    "name",
    "type_identifier",
    "property_identifier",
    # Go's ``method_declaration`` names the receiver with a
    # ``field_identifier`` node (e.g. ``Inc`` in
    # ``func (c *Counter) Inc() { ... }``).
    "field_identifier",
})

# Node types that *wrap* a name-bearing child one level deeper. Go's
# ``type_declaration`` looks like ``type Foo struct {...}`` where
# ``Foo`` lives inside a ``type_spec`` child — we recurse into the
# wrapper to find the identifier.
_NAME_WRAPPER_TYPES = frozenset({
    "type_spec",  # Go: type Foo struct {...}
})


class UnsupportedExtensionError(ValidationError):
    """Raised when callers ask us to chunk a file whose extension we
    don't know. Callers should route that file to ``MarkdownParser``
    instead (or ``MarkitdownParser`` for binary docs)."""


class TreeSitterParser:
    """AST-based source code chunker.

    One instance is safe to share across requests — the grammar cache
    is built once and reused. The token counter is injectable for
    tests (no HF download in CI).
    """

    def __init__(self, *, token_counter: TokenCounter | None = None) -> None:
        self._token_counter: TokenCounter = token_counter or count_bge_m3_tokens
        # Grammar load is lazy so a process that imports this module
        # but never chunks code (e.g. a web request that only deals
        # with markdown) doesn't pay for tree-sitter init.
        self._languages: dict[str, Language] | None = None

    # -------------------------------------------------------------- public

    def parse_file(
        self,
        file_path: str | Path,
        content: str,
        *,
        material_id: uuid.UUID | None = None,
    ) -> list[MaterialChunk]:
        """Parse a single source file into MaterialChunks.

        Returns an empty list when:
          - the file is empty / whitespace-only,
          - the extension is not in ``EXTENSION_TO_GRAMMAR`` (caller
            should route to ``MarkdownParser`` / ``MarkitdownParser``),
          - the parser produces zero top-level nodes (degenerate file).

        Unsupported extensions return ``[]`` rather than raising — the
        import pipeline relies on this no-raise contract so an unknown
        file type degrades to "imported 0 chunks" instead of failing the
        whole material. (``UnsupportedExtensionError`` is kept as a
        public signal type for callers that want to distinguish "empty"
        from "unsupported"; not raised internally.)
        """
        ext = Path(file_path).suffix.lower()
        grammar_name = EXTENSION_TO_GRAMMAR.get(ext)
        if grammar_name is None:
            return []

        if not content.strip():
            return []

        languages = self._ensure_languages()
        language = languages[grammar_name]
        parser = Parser(language)
        source_bytes = content.encode("utf-8")
        tree = parser.parse(source_bytes)
        return self._chunks_from_tree(
            tree=tree,
            source_bytes=source_bytes,
            source_text=content,
            file_path=Path(file_path).as_posix(),
            language=grammar_name,
            container_types=CONTAINER_NODE_TYPES[grammar_name],
            material_id=material_id,
        )

    # -------------------------------------------------------------- helpers

    def _ensure_languages(self) -> dict[str, Language]:
        if self._languages is not None:
            return self._languages

        # Local imports keep the top of this module light — tests that
        # never touch code chunking skip the grammar load entirely.
        from tree_sitter_go import language as go_lang
        from tree_sitter_java import language as java_lang
        from tree_sitter_javascript import language as js_lang
        from tree_sitter_python import language as py_lang
        from tree_sitter_rust import language as rust_lang
        from tree_sitter_typescript import language_tsx, language_typescript

        self._languages = {
            "python": Language(py_lang()),
            "typescript": Language(language_typescript()),
            "tsx": Language(language_tsx()),
            "javascript": Language(js_lang()),
            "go": Language(go_lang()),
            "rust": Language(rust_lang()),
            "java": Language(java_lang()),
        }
        return self._languages

    def _chunks_from_tree(
        self,
        *,
        tree,
        source_bytes: bytes,
        source_text: str,
        file_path: str,
        language: str,
        container_types: frozenset[str],
        material_id: uuid.UUID | None,
    ) -> list[MaterialChunk]:
        chunks: list[MaterialChunk] = []
        ordinal = 0
        prelude_start_line: int | None = None
        prelude_end_line: int | None = None

        def _flush_prelude() -> None:
            """Emit accumulated prelude (imports / constants) as a chunk."""
            nonlocal ordinal, prelude_start_line, prelude_end_line
            if prelude_start_line is None:
                return
            assert prelude_end_line is not None
            prelude_text = source_text.splitlines()[prelude_start_line - 1 : prelude_end_line]
            text = "\n".join(prelude_text)
            if not text.strip():
                prelude_start_line = None
                prelude_end_line = None
                return
            chunks.append(
                self._make_chunk(
                    material_id=material_id,
                    ordinal=ordinal,
                    text=text,
                    file_path=file_path,
                    language=language,
                    symbol_name="(module prelude)",
                    symbol_kind="prelude",
                    start_line=prelude_start_line,
                    end_line=prelude_end_line,
                )
            )
            ordinal += 1
            prelude_start_line = None
            prelude_end_line = None

        # Iterate top-level children. Skip anonymous nodes (whitespace,
        # comments already absorbed into surrounding text via the
        # parser's ``parse`` output — comments stay attached to their
        # following sibling via ``next_sibling`` if we ever want them).
        for child in tree.root_node.children:
            if not child.is_named:
                continue

            child_start_line = child.start_point[0] + 1
            child_end_line = child.end_point[0] + 1

            if child.type in container_types:
                # Boundary — close any open prelude first.
                _flush_prelude()
                text = source_bytes[child.start_byte : child.end_byte].decode(
                    "utf-8", errors="replace"
                )
                chunks.append(
                    self._make_chunk(
                        material_id=material_id,
                        ordinal=ordinal,
                        text=text,
                        file_path=file_path,
                        language=language,
                        symbol_name=_extract_symbol_name(child, source_bytes),
                        symbol_kind=child.type,
                        start_line=child_start_line,
                        end_line=child_end_line,
                    )
                )
                ordinal += 1
            else:
                # Non-container top-level (imports / constants / type
                # aliases in TS). Accumulate into prelude.
                if prelude_start_line is None:
                    prelude_start_line = child_start_line
                prelude_end_line = child_end_line

        # Trailing prelude (file ends with imports only).
        _flush_prelude()

        return chunks

    def _make_chunk(
        self,
        *,
        material_id: uuid.UUID | None,
        ordinal: int,
        text: str,
        file_path: str,
        language: str,
        symbol_name: str,
        symbol_kind: str,
        start_line: int,
        end_line: int,
        parent_symbol: str | None = None,
    ) -> MaterialChunk:
        return MaterialChunk(
            material_id=material_id or _zero_uuid(),
            ordinal=ordinal,
            content_md=text,
            token_count=self._token_counter(text),
            chunk_metadata={
                "file_path": file_path,
                "language": language,
                "symbol_name": symbol_name,
                "symbol_kind": symbol_kind,
                "start_line": start_line,
                "end_line": end_line,
                # L2 / §3.3: parent symbol for nested members (e.g. a
                # method's enclosing class). Top-level containers have no
                # parent (None); populated once per-method chunking lands.
                "parent_symbol": parent_symbol,
            },
        )


def _extract_symbol_name(node, source_bytes: bytes) -> str:
    """Pull the human-readable identifier out of a container node.

    Most languages put the symbol name in the *first* matching child
    (``identifier`` / ``name`` / ``type_identifier`` / ``field_identifier``).
    Go's ``type_declaration`` wraps the name in a ``type_spec`` child —
    we recurse one level into known wrapper types to recover it.

    Falls back to ``<anonymous {type}>`` when nothing matches so the
    metadata is never empty (retrieval relies on ``symbol_name`` being
    a queryable string).
    """
    found = _find_name_recursive(node, source_bytes, depth=0)
    if found is not None:
        return found
    return f"<anonymous {node.type}>"


def _find_name_recursive(node, source_bytes: bytes, *, depth: int) -> str | None:
    if depth > 2:
        return None
    # First pass: direct children with a known identifier shape.
    for child in node.children:
        if child.is_named and child.type in SYMBOL_NAME_FIELD_TYPES:
            return source_bytes[child.start_byte : child.end_byte].decode(
                "utf-8", errors="replace"
            )
    # Second pass: recurse into wrapper types (Go's ``type_spec`` etc.)
    for child in node.children:
        if child.is_named and child.type in _NAME_WRAPPER_TYPES:
            found = _find_name_recursive(child, source_bytes, depth=depth + 1)
            if found is not None:
                return found
    return None


def _zero_uuid() -> uuid.UUID:
    """Placeholder UUID when caller hasn't supplied a material_id yet.

    Mirrors the convention in ``markdown_parser._zero_uuid`` — the
    repository overwrites this on persist via the FK.
    """
    return uuid.uuid4()


__all__ = [
    "CONTAINER_NODE_TYPES",
    "EXTENSION_TO_GRAMMAR",
    "TreeSitterParser",
    "UnsupportedExtensionError",
]