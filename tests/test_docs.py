from __future__ import annotations

from contextlib import closing
import sqlite3
import zipfile
from pathlib import Path

from houdocs.db.schema import initialize_docs_database
from houdocs.docs.bookish import BookishDocumentParser
from houdocs.docs.index import DocumentIndexer, classify_document
from houdocs.docs.models import Document, DocumentSection
from houdocs.docs.read import DocumentReader
from houdocs.docs.repository import DocumentRepository
from houdocs.docs.source import cache_bookish_trees


def _repository(database: Path) -> DocumentRepository:
    initialize_docs_database(database)
    return DocumentRepository(database)


def test_cache_bookish_trees_preserves_help_root_priority(tmp_path: Path) -> None:
    high = tmp_path / "high"
    low = tmp_path / "low"
    high.mkdir()
    low.mkdir()
    with zipfile.ZipFile(high / "vex.zip", "w") as archive:
        archive.writestr("functions/noise.txt", "= High Noise =\n")
    with zipfile.ZipFile(low / "vex.zip", "w") as archive:
        archive.writestr("functions/noise.txt", "= Low Noise =\n")
        archive.writestr("functions/random.txt", "= Random =\n")

    cached = cache_bookish_trees((high, low), tmp_path / "cache")

    assert [item.relative_path for item in cached] == [
        "vex/functions/noise.txt",
        "vex/functions/random.txt",
    ]
    assert cached[0].cached_path.read_text(encoding="utf-8") == "= High Noise =\n"


def test_loose_txt_precedes_archive_member_in_same_root(tmp_path: Path) -> None:
    source = tmp_path / "help"
    source.mkdir()
    (source / "commands").mkdir()
    (source / "commands" / "opadd.txt").write_text("= Loose =\n", encoding="utf-8")
    with zipfile.ZipFile(source / "commands.zip", "w") as archive:
        archive.writestr("opadd.txt", "= Archived =\n")

    cached = cache_bookish_trees((source,), tmp_path / "cache")

    assert [item.relative_path for item in cached] == ["commands/opadd.txt"]
    assert cached[0].cached_path.read_text(encoding="utf-8") == "= Loose =\n"


def test_archive_members_cannot_escape_cache_with_windows_separators(tmp_path: Path) -> None:
    source = tmp_path / "help"
    source.mkdir()
    with zipfile.ZipFile(source / "commands.zip", "w") as archive:
        archive.writestr(r"..\..\escape.txt", "escape")
        archive.writestr("safe.txt", "= Safe =\n")

    destination = tmp_path / "cache"
    cached = cache_bookish_trees((source,), destination)

    assert [item.relative_path for item in cached] == ["commands/safe.txt"]
    assert not (tmp_path / "escape.txt").exists()


def test_invalid_archive_is_reported_and_other_documents_continue(
    tmp_path: Path,
) -> None:
    source = tmp_path / "help"
    source.mkdir()
    (source / "credits.txt").write_text("= Credits =\n", encoding="utf-8")
    (source / "broken.zip").write_bytes(b"not a zip")
    issues: list[tuple[str, str, str | None]] = []

    cached = cache_bookish_trees(
        (source,),
        tmp_path / "cache",
        on_error=lambda kind, detail, document: issues.append((kind, detail, document)),
    )

    assert [item.relative_path for item in cached] == ["credits.txt"]
    assert issues[0][0] == "docs_archive_invalid"
    assert issues[0][2] == "broken.zip"


def test_bookish_parser_preserves_headings_anchors_and_at_sections() -> None:
    parser = BookishDocumentParser()
    source = '''= Geometry =
#context: sop
"""Geometry overview."""

== Noise == (noise)
Add noise.
{{{
#!vex
v@P += noise(v@P);
}}}

@parameters
::Amplitude:
    Controls noise strength.
'''

    sections = parser.parse(source, document_id="doc", kind="vex")

    assert sections[1].section_id == "doc#noise"
    assert sections[2].section_id == "doc#parameters"
    assert sections[1].heading_path == ("Geometry", "Noise")
    assert sections[2].heading_path == ("Geometry", "Parameters")
    assert sections[1].text.startswith("Geometry\nNoise\n")
    assert "v@P += noise(v@P);" in sections[1].text


def test_classify_document_domains() -> None:
    assert classify_document("hom/hou/Node.txt") == "hom"
    assert classify_document("vex/functions/noise.txt") == "vex"
    assert classify_document("nodes/sop/attribwrangle.txt") == "node-doc"
    assert (
        classify_document("examples/nodes/sop/attribwrangle/Example.txt") == "example"
    )
    assert classify_document("basics/network.txt") == "concept"


def test_document_indexer_indexes_every_cached_document(tmp_path: Path) -> None:
    source = tmp_path / "help"
    source.mkdir()
    document_path = source / "concept.txt"
    document_path.write_text("= Concept =\n\nOne.\n", encoding="utf-8")
    first_repository = _repository(tmp_path / "first.db")
    first = DocumentIndexer(
        repository=first_repository,
        parser=BookishDocumentParser(),
        cache_directory=tmp_path / "first-cache",
        token_counter=len,
    ).index_all(source, houdini_version="22.0.429")

    document_path.write_text("= Concept =\n\nTwo.\n", encoding="utf-8")
    second_repository = _repository(tmp_path / "second.db")
    second = DocumentIndexer(
        repository=second_repository,
        parser=BookishDocumentParser(),
        cache_directory=tmp_path / "second-cache",
        token_counter=len,
    ).index_all(source, houdini_version="22.0.429")

    assert first == {"total": 1, "indexed": 1, "failed": 0}
    assert second == {"total": 1, "indexed": 1, "failed": 0}
    assert "Two." in second_repository.all_sections()[0].text


def test_parse_failure_is_reported_without_partial_document(tmp_path: Path) -> None:
    class FailingParser(BookishDocumentParser):
        def parse(self, source: str, *, document_id: str, kind: str):
            raise ValueError("broken bookish")

    source = tmp_path / "help"
    source.mkdir()
    document_path = source / "page.txt"
    document_path.write_text("broken", encoding="utf-8")
    repository = _repository(tmp_path / "docs.db")
    issues: list[tuple[str, str, str | None]] = []
    failing = DocumentIndexer(
        repository=repository,
        parser=FailingParser(),
        cache_directory=tmp_path / "cache",
        token_counter=len,
    )

    result = failing.index_all(
        source,
        houdini_version="22.0.429",
        on_error=lambda kind, detail, document: issues.append((kind, detail, document)),
    )

    assert result["failed"] == 1
    assert repository.all_documents() == []
    assert issues == [("bookish_parse_error", "ValueError: broken bookish", "page.txt")]


def test_initialize_docs_database_contains_documents_and_sections_schema(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "docs.db")
    assert repository.all_documents() == []
    with closing(sqlite3.connect(tmp_path / "docs.db")) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        }
        document_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(documents)")
        }
        section_columns = {
            row[1]: row
            for row in connection.execute("PRAGMA table_info(sections)")
        }
    assert {"documents", "sections"}.issubset(tables)
    assert "content_hash" not in document_columns
    assert "token_count" in section_columns
    assert section_columns["token_count"][3] == 1


def test_document_indexer_persists_injected_token_count(tmp_path: Path) -> None:
    source = tmp_path / "help"
    source.mkdir()
    (source / "page.txt").write_text(
        "= Page =\n\nIntro.\n\n== Details ==\n\nMore.\n",
        encoding="utf-8",
    )
    repository = _repository(tmp_path / "docs.db")
    seen: list[str] = []

    def count_tokens(text: str) -> int:
        seen.append(text)
        return 1000 + len(seen)

    DocumentIndexer(
        repository=repository,
        parser=BookishDocumentParser(),
        cache_directory=tmp_path / "cache",
        token_counter=count_tokens,
    ).index_all(source)

    document = repository.documents_for_title("Page")[0]
    sections = repository.sections_for_document(document.document_id)
    assert [section.token_count for section in sections] == [1001, 1002]
    assert seen == [section.text for section in sections]


def test_document_indexer_reports_bounded_progress(tmp_path: Path) -> None:
    source = tmp_path / "help"
    source.mkdir()
    (source / "a.txt").write_text("= A =\n", encoding="utf-8")
    (source / "b.txt").write_text("= B =\n", encoding="utf-8")
    progress: list[tuple[int, int]] = []
    indexer = DocumentIndexer(
        repository=_repository(tmp_path / "docs.db"),
        parser=BookishDocumentParser(),
        cache_directory=tmp_path / "cache",
        token_counter=len,
    )

    indexer.index_all(
        source, progress=lambda current, total: progress.append((current, total))
    )

    assert progress == [(0, 2), (1, 2), (2, 2)]


def test_section_reads_use_single_query_and_preserve_document_heading_context(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import houdocs.docs.repository as repository_module

    source = tmp_path / "help"
    source.mkdir()
    (source / "a.txt").write_text(
        "= Alpha =\n\nAlpha intro.\n\n== Child ==\n\nAlpha child.\n",
        encoding="utf-8",
    )
    (source / "b.txt").write_text(
        "= Beta =\n\nBeta intro.\n\n== Child ==\n\nBeta child.\n",
        encoding="utf-8",
    )
    repository = _repository(tmp_path / "docs.db")
    DocumentIndexer(
        repository=repository,
        parser=BookishDocumentParser(),
        cache_directory=tmp_path / "cache",
        token_counter=len,
    ).index_all(source)
    alpha = repository.documents_for_title("Alpha")[0]
    alpha_sections = repository.sections_for_document(alpha.document_id)
    child_id = alpha_sections[-1].section_id

    original_connect = repository_module.connect_readonly
    statements: list[str] = []

    def traced_connect(path: Path) -> sqlite3.Connection:
        connection = original_connect(path)
        connection.set_trace_callback(lambda statement: statements.append(statement.strip()))
        return connection

    monkeypatch.setattr(repository_module, "connect_readonly", traced_connect)

    statements.clear()
    all_sections = repository.all_sections()
    assert len(statements) == 1
    assert [section.heading_path for section in all_sections] == [
        ("Alpha",),
        ("Alpha", "Child"),
        ("Beta",),
        ("Beta", "Child"),
    ]

    statements.clear()
    sections = repository.sections_for_document(alpha.document_id)
    assert len(statements) == 1
    assert [section.heading_path for section in sections] == [
        ("Alpha",),
        ("Alpha", "Child"),
    ]

    statements.clear()
    section = repository.section(child_id)
    assert len(statements) == 1
    assert section.heading_path == ("Alpha", "Child")


def test_anonymous_section_path_uses_one_based_parser_ordinal() -> None:
    section = DocumentSection(
        section_id="doc#1",
        document_id="doc",
        ordinal=1,
        anchor=None,
        heading=None,
        heading_path=(),
        heading_level=None,
        kind="concept",
        content_hash="hash",
        token_count=1,
        text="anonymous",
    )

    assert DocumentReader._section_path(section) == ["section 1"]


def test_hash_only_section_name_does_not_match_anonymous_section(tmp_path: Path) -> None:
    repository = _repository(tmp_path / "docs.db")
    document = Document("doc", "Page", "page.txt", "concept", None)
    section = DocumentSection(
        section_id="doc#1",
        document_id="doc",
        ordinal=1,
        anchor=None,
        heading=None,
        heading_path=(),
        heading_level=None,
        kind="concept",
        content_hash="hash",
        token_count=1,
        text="anonymous",
    )
    repository.insert_document(document, [section])

    assert repository.sections_matching("doc", "#") == []


def test_paths_differing_only_by_case_keep_first_and_report_collision(
    tmp_path: Path,
) -> None:
    source = tmp_path / "help"
    source.mkdir()
    with zipfile.ZipFile(source / "hom.zip", "w") as archive:
        archive.writestr("hou/Node.txt", "= hou.Node =\nCLASS\n")
        archive.writestr("hou/node.txt", "= hou.node =\nFUNCTION\n")
    issues: list[tuple[str, str, str | None]] = []

    cached = cache_bookish_trees(
        (source,),
        tmp_path / "cache",
        on_error=lambda kind, detail, document: issues.append((kind, detail, document)),
    )

    assert [item.relative_path for item in cached] == ["hom/hou/Node.txt"]
    assert cached[0].cached_path.read_text(encoding="utf-8") == "= hou.Node =\nCLASS\n"
    assert [(kind, document) for kind, _detail, document in issues] == [
        ("docs_source_case_collision", "hom/hou/node.txt")
    ]
