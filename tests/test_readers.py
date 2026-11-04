from __future__ import annotations

from pathlib import Path

import pytest

from houdocs.db.connection import connect_writable
from houdocs.db.schema import initialize_docs_database
from houdocs.docs.bookish import BookishDocumentParser
from houdocs.docs.index import DocumentIndexer
from houdocs.docs.models import Document
from houdocs.docs.read import DocumentReader
from houdocs.docs.repository import DocumentRepository
from houdocs.errors import HouDocsError
from houdocs.init.probe import RuntimeNodeSnapshot, RuntimeParameterSnapshot
from houdocs.node.index import NodeIndexer
from houdocs.node.models import (
    NodeDocumentRecord,
    NodeParameter,
    NodeParameterDoc,
    NodeParameterLink,
    NodePort,
    NodeRelated,
    NodeTypeDocument,
)
from houdocs.node.read import NodeReader
from houdocs.node.repository import NodeRepository
from houdocs.python_docs.index import PythonIndexer
from houdocs.python_docs.read import PythonDocumentReader
from houdocs.python_docs.repository import PythonRepository
from houdocs.vex_docs.index import VexIndexer
from houdocs.vex_docs.read import VexDocumentReader
from houdocs.vex_docs.repository import VexRepository


def _runtime_nodes(rows: tuple[dict[str, object], ...]) -> tuple[RuntimeNodeSnapshot, ...]:
    result: list[RuntimeNodeSnapshot] = []
    for row in rows:
        parameters = tuple(
            RuntimeParameterSnapshot(
                ordinal=raw.get("parameter_ordinal") if isinstance(raw.get("parameter_ordinal"), int) else None,
                parm_id=str(raw.get("id") or ""),
                label=str(raw.get("label") or ""),
                folder_path=tuple(raw.get("folder_path") or ()),
                parm_type=str(raw.get("type") or ""),
                multiparm=bool(raw.get("is_multiparm")),
            )
            for raw in row.get("parameters", [])
            if isinstance(raw, dict)
        )
        result.append(
            RuntimeNodeSnapshot(
                category=str(row.get("category") or ""),
                internal_name=str(row.get("name") or ""),
                canonical_name=str(row.get("canonical_name") or ""),
                min_inputs=row.get("min_inputs") if isinstance(row.get("min_inputs"), int) else None,
                max_inputs=row.get("max_inputs") if isinstance(row.get("max_inputs"), int) else None,
                max_outputs=row.get("max_outputs") if isinstance(row.get("max_outputs"), int) else None,
                parameters=parameters,
                parameter_error=(
                    str(row["parameter_error"]) if row.get("parameter_error") else None
                ),
            )
        )
    return tuple(result)


def _repository(database: Path) -> DocumentRepository:
    initialize_docs_database(database)
    return DocumentRepository(database)


def _base(source: Path, state: Path) -> DocumentRepository:
    repository = _repository(state / "docs.db")
    DocumentIndexer(
        repository=repository,
        parser=BookishDocumentParser(),
        cache_directory=state / "docs",
        token_counter=len,
    ).index_all(source, houdini_version="22.0.429")
    return repository


def test_read_returns_page_or_named_section_only(tmp_path: Path) -> None:
    source = tmp_path / "help"
    source.mkdir()
    (source / "page.txt").write_text(
        "= Page =\n\nIntro.\n\n== Details == (details)\n\nMore.\n",
        encoding="utf-8",
    )
    docs = _base(source, tmp_path / "state")
    reader = DocumentReader(docs)

    page = reader.read("Page")
    section = reader.read("Page", "details")

    assert set(page) == {"text"}
    assert "Intro." in page["text"] and "More." in page["text"]
    assert set(section) == {"text"}
    assert "More." in section["text"]


def test_sections_lists_readable_paths_and_persisted_token_counts(
    tmp_path: Path,
) -> None:
    source = tmp_path / "help"
    source.mkdir()
    (source / "page.txt").write_text(
        "= Page =\n\nIntro.\n\n== First ==\n\nOne.\n\n=== Details ===\n\nTwo.\n",
        encoding="utf-8",
    )
    docs = _base(source, tmp_path / "state")
    reader = DocumentReader(docs)
    stored = docs.sections_for_document(docs.documents_for_title("Page")[0].document_id)

    assert reader.sections("Page") == {
        "sections": [
            {"path": ["Page"], "tokens": stored[0].token_count},
            {"path": ["First"], "tokens": stored[1].token_count},
            {"path": ["First", "Details"], "tokens": stored[2].token_count},
        ]
    }


def test_sections_reuses_read_pick_for_ambiguous_titles(tmp_path: Path) -> None:
    source = tmp_path / "help"
    (source / "nodes" / "lop").mkdir(parents=True)
    (source / "nodes" / "sop").mkdir(parents=True)
    (source / "nodes" / "lop" / "same.txt").write_text(
        "= Same =\n\nLOP.\n", encoding="utf-8"
    )
    (source / "nodes" / "sop" / "same.txt").write_text(
        "= Same =\n\nSOP.\n", encoding="utf-8"
    )
    reader = DocumentReader(_base(source, tmp_path / "state"))

    with pytest.raises(HouDocsError) as caught:
        reader.sections("Same")
    assert caught.value.error.choices == ("LOP / Same", "SOP / Same")
    assert reader.sections("Same", pick=2)["sections"][0]["path"] == ["Same"]


def test_read_ambiguous_title_lists_numbered_choices_and_pick_selects_one(
    tmp_path: Path,
) -> None:
    source = tmp_path / "help"
    (source / "nodes" / "lop").mkdir(parents=True)
    (source / "nodes" / "sop").mkdir(parents=True)
    (source / "nodes" / "lop" / "copytopoints.txt").write_text(
        "= Copy to Points =\n\nLOP article.\n", encoding="utf-8"
    )
    (source / "nodes" / "sop" / "copytopoints.txt").write_text(
        "= Copy to Points =\n\nSOP article.\n", encoding="utf-8"
    )
    reader = DocumentReader(_base(source, tmp_path / "state"))

    with pytest.raises(HouDocsError) as caught:
        reader.read("Copy to Points")
    assert caught.value.error.code == "document_ambiguous"
    assert caught.value.error.detail is None
    assert caught.value.error.choices == (
        "LOP / Copy to Points",
        "SOP / Copy to Points",
    )

    assert reader.read("Copy to Points", pick=1) == {
        "text": "Copy to Points\nLOP article."
    }
    assert reader.read("Copy to Points", pick=2) == {
        "text": "Copy to Points\nSOP article."
    }


def test_read_section_ambiguity_uses_native_human_readable_choices(
    tmp_path: Path,
) -> None:
    source = tmp_path / "help"
    source.mkdir()
    (source / "page.txt").write_text(
        "= Page =\n\n== First ==\n\n=== Details ===\n\nOne.\n\n"
        "== Second ==\n\n=== Details ===\n\nTwo.\n",
        encoding="utf-8",
    )
    reader = DocumentReader(_base(source, tmp_path / "state"))

    with pytest.raises(HouDocsError) as caught:
        reader.read("Page", "Details")

    assert caught.value.error.code == "document_section_ambiguous"
    assert caught.value.error.detail is None
    assert caught.value.error.choices == ("First/Details", "Second/Details")


def test_read_pick_rejects_candidate_number_outside_available_range(
    tmp_path: Path,
) -> None:
    source = tmp_path / "help"
    source.mkdir()
    (source / "page.txt").write_text("= Page =\n\nBody.\n", encoding="utf-8")
    reader = DocumentReader(_base(source, tmp_path / "state"))

    with pytest.raises(HouDocsError) as caught:
        reader.read("Page", pick=2)
    assert caught.value.error.code == "document_pick_out_of_range"


def test_read_pick_rejects_zero(tmp_path: Path) -> None:
    source = tmp_path / "help"
    source.mkdir()
    (source / "page.txt").write_text("= Page =\n\nBody.\n", encoding="utf-8")
    reader = DocumentReader(_base(source, tmp_path / "state"))

    with pytest.raises(HouDocsError) as caught:
        reader.read("Page", pick=0)
    assert caught.value.error.code == "document_pick_out_of_range"


def test_read_pick_rejects_negative(tmp_path: Path) -> None:
    source = tmp_path / "help"
    source.mkdir()
    (source / "page.txt").write_text("= Page =\n\nBody.\n", encoding="utf-8")
    reader = DocumentReader(_base(source, tmp_path / "state"))

    with pytest.raises(HouDocsError) as caught:
        reader.read("Page", pick=-1)
    assert caught.value.error.code == "document_pick_out_of_range"


def test_specialized_readers_resolve_direct_indexes_and_reuse_sections(
    tmp_path: Path,
) -> None:
    source = tmp_path / "help"
    (source / "hom" / "hou").mkdir(parents=True)
    (source / "vex" / "functions").mkdir(parents=True)
    (source / "nodes" / "sop").mkdir(parents=True)
    (source / "hom" / "hou" / "Node.txt").write_text(
        "= hou.Node =\n#type: homclass\n\n::`setInput(self, input_index, node)`:\n    Connect input.\n",
        encoding="utf-8",
    )
    (source / "vex" / "functions" / "xyzdist.txt").write_text(
        "= xyzdist =\n\n#type: vex\n#context: sop\n#group: geometry\n\n:usage: `float xyzdist(int geo, vector p)`\n    Distance.\n",
        encoding="utf-8",
    )
    (source / "nodes" / "sop" / "example.txt").write_text(
        "#type: node\n#context: sop\n#internal: example\n= Example =\n\n@parameters\nStrength:\n    #id: strength\n    Amount.\n",
        encoding="utf-8",
    )
    state = tmp_path / "state"
    docs = _base(source, state)
    PythonIndexer(
        documents=docs,
        repository=PythonRepository(state / "docs.db"),
        docs_directory=state / "docs",
    ).index_all()
    VexIndexer(
        documents=docs,
        repository=VexRepository(state / "docs.db"),
        docs_directory=state / "docs",
    ).index_all()
    NodeIndexer(
        documents=docs,
        repository=NodeRepository(state / "docs.db"),
        docs_directory=state / "docs",
        report_directory=state / "reports",
    ).index_all(
        _runtime_nodes((
            {
                "category": "Sop",
                "name": "example",
                "canonical_name": "Sop/example",
                "min_inputs": 2,
                "max_inputs": 4,
                "max_outputs": 1,
                "parameters": [
                    {
                        "parameter_ordinal": 0,
                        "id": "strength",
                        "label": "Strength",
                        "folder_path": [],
                        "type": "Float",
                        "is_multiparm": False,
                    },
                    {
                        "parameter_ordinal": 1,
                        "id": "mode",
                        "label": "Mode",
                        "folder_path": [],
                        "type": "Menu",
                        "is_multiparm": False,
                    },
                ],
            },
        )),
        houdini_version="22.0.429",
    )

    py = PythonDocumentReader(
        documents=docs, repository=PythonRepository(state / "docs.db")
    ).read("hou.Node.setInput")
    vex = VexDocumentReader(
        documents=docs, repository=VexRepository(state / "docs.db")
    ).read("xyzdist")
    node = NodeReader(
        documents=docs,
        repository=NodeRepository(state / "docs.db"),
        token_counter=len,
    ).read("Sop/example")

    assert py["kind"] == "method"
    assert py["signatures"] == ["setInput(self, input_index, node)"]
    assert py["text"].startswith("setInput(self, input_index, node)")
    assert "::`" not in py["text"]
    assert "Connect input." in py["text"]
    assert vex["contexts"] == ["sop"]
    assert vex["group"] == "geometry"
    assert vex["signatures"] == ["float xyzdist(int geo, vector p)"]
    assert ":usage:" not in vex["text"]
    assert "float xyzdist(int geo, vector p)" in vex["text"]
    assert "Distance." in vex["text"]
    assert node == {
        "inputs": [
            {"label": "Input 1", "tokens": 0},
            {"label": "Input 2", "tokens": 0},
            {"label": "Input 3", "tokens": 0},
            {"label": "Input 4", "tokens": 0},
        ],
        "outputs": [{"label": "Output 1", "tokens": 0}],
        "parameters": [
            {
                "id": "strength",
                "label": "Strength",
                "tokens": 7,
                "type": "Float",
            },
            {
                "id": "mode",
                "label": "Mode",
                "tokens": 0,
                "type": "Menu",
            },
        ],
    }
    assert NodeReader(
        documents=docs,
        repository=NodeRepository(state / "docs.db"),
        token_counter=len,
    ).read("Sop/example/parameters/strength") == {"description": "Amount."}
    reader = NodeReader(
        documents=docs,
        repository=NodeRepository(state / "docs.db"),
        token_counter=len,
    )
    assert reader.read("Sop/example/parameters/mode") == {"description": ""}
    assert reader.read("Sop/example/inputs/0") == {"description": ""}
    assert reader.read("Sop/example/outputs/0") == {"description": ""}


def test_node_reader_returns_only_compact_operational_metadata(tmp_path: Path) -> None:
    database = tmp_path / "docs.db"
    documents = _repository(database)
    documents.insert_document(
        Document(
            "node-doc",
            "Example",
            "nodes/sop/example.txt",
            "node-doc",
            "22.0.429",
        ),
        [],
    )
    repository = NodeRepository(database)
    repository.insert_all(
        [
            NodeDocumentRecord(
                node_type=NodeTypeDocument(
                    "Sop/example",
                    "node-doc",
                    "sop",
                    None,
                    "example",
                    None,
                    "Sop",
                    "Sop/example",
                    1000,
                    "houdini",
                    None,
                ),
                parameters=(
                    NodeParameter(
                        "p0",
                        "Sop/example",
                        0,
                        "group",
                        "Group",
                        ("Code",),
                        "parmTemplateType.String",
                        False,
                        True,
                    ),
                    NodeParameter(
                        "p1",
                        "Sop/example",
                        1,
                        "bindings",
                        "Bindings",
                        ("Bindings",),
                        "parmTemplateType.Folder",
                        True,
                        True,
                    ),
                ),
                parameter_docs=(
                    NodeParameterDoc(
                        "d0",
                        "Sop/example",
                        0,
                        "Group",
                        ("Code",),
                        "Select geometry.",
                        (),
                        None,
                    ),
                    NodeParameterDoc(
                        "d1",
                        "Sop/example",
                        1,
                        "Group Bindings",
                        ("Bindings",),
                        "Repeated bindings.",
                        (),
                        None,
                    ),
                    NodeParameterDoc(
                        "d2",
                        "Sop/example",
                        2,
                        "Unknown",
                        (),
                        "Unresolved documentation.",
                        (),
                        "no_houdini_match",
                    ),
                ),
                parameter_links=(
                    NodeParameterLink("d0", "p0", 0, "houdini-label"),
                    NodeParameterLink("d1", "p1", 0, "houdini-label"),
                ),
                ports=(
                    NodePort("Sop/example", "input", 1, "Target", "Target geometry."),
                    NodePort("Sop/example", "input", 0, "Source", "Source geometry."),
                    NodePort("Sop/example", "output", 0, "Output", "Result geometry."),
                ),
                related=(
                    NodeRelated(
                        "Sop/example",
                        0,
                        "node",
                        "Node:sop/copy",
                        None,
                        "Sop/copy",
                        True,
                        None,
                    ),
                    NodeRelated(
                        "Sop/example",
                        1,
                        "concept",
                        "/model/copying",
                        "Copying",
                        "/model/copying",
                        True,
                        None,
                    ),
                    NodeRelated(
                        "Sop/example",
                        2,
                        "node",
                        "Node:sop/missing",
                        None,
                        None,
                        False,
                        "node_target_unresolved",
                    ),
                ),
            )
        ]
    )

    node = NodeReader(
        documents=documents, repository=repository, token_counter=len
    ).read("sop/example")

    assert node == {
        "inputs": [
            {"label": "Source", "tokens": 16},
            {"label": "Target", "tokens": 16},
        ],
        "outputs": [
            {"label": "Output", "tokens": 16},
        ],
        "parameters": [
            {
                "id": "group",
                "label": "Group",
                "tokens": 16,
                "type": "String",
            },
            {
                "id": "bindings",
                "label": "Bindings",
                "tokens": 18,
                "type": "Folder",
                "multiparm": True,
            },
            {
                "ordinal": 2,
                "label": "Unknown",
                "tokens": 25,
            },
        ],
        "related": ["sop/copy", "/model/copying"],
    }

    reader = NodeReader(documents=documents, repository=repository, token_counter=len)
    assert reader.read("sop/example/inputs/0") == {"description": "Source geometry."}
    assert reader.read("sop/example/inputs/1") == {"description": "Target geometry."}
    assert reader.read("sop/example/outputs/0") == {"description": "Result geometry."}
    assert reader.read("sop/example/parameters/group") == {
        "description": "Select geometry."
    }
    assert reader.read("sop/example/parameters/bindings") == {
        "description": "Repeated bindings."
    }
    assert reader.read("sop/example/parameters/2") == {
        "description": "Unresolved documentation."
    }


def test_node_repository_resolves_duplicate_canonical_names_by_priority(
    tmp_path: Path,
) -> None:
    database = tmp_path / "docs.db"
    documents = _repository(database)
    documents.insert_document(
        Document("lower", "Lower", "nodes/sop/foo.txt", "node", "22.0.429"),
        [],
    )
    documents.insert_document(
        Document(
            "higher", "Higher", "nodes/sop/foo-2.txt", "node", "22.0.429"
        ),
        [],
    )
    repository = NodeRepository(database)
    repository.insert_all(
        [
            NodeDocumentRecord(
                node_type=NodeTypeDocument(
                    "a",
                    "lower",
                    "sop",
                    None,
                    "foo",
                    None,
                    "Sop",
                    "Sop/foo",
                    1,
                    "houdini",
                    None,
                ),
                parameters=(),
                parameter_docs=(),
                parameter_links=(),
                ports=(),
                related=(),
            ),
            NodeDocumentRecord(
                node_type=NodeTypeDocument(
                    "z",
                    "higher",
                    "sop",
                    None,
                    "foo",
                    None,
                    "Sop",
                    "Sop/foo",
                    1001,
                    "houdini",
                    None,
                ),
                parameters=(),
                parameter_docs=(),
                parameter_links=(),
                ports=(),
                related=(),
            ),
        ]
    )

    resolved = repository.resolve("Sop/foo")

    assert resolved is not None
    assert resolved.document_id == "higher"

    bare = repository.resolve("foo")

    assert bare is not None
    assert bare.document_id == "higher"
    assert bare.record.node_type.document_id == "higher"


def test_node_repository_rejects_invalid_serialized_metadata(tmp_path: Path) -> None:
    database = tmp_path / "docs.db"
    documents = _repository(database)
    documents.insert_document(
        Document("doc", "Example", "nodes/sop/example.txt", "node", "22.0.429"),
        [],
    )
    repository = NodeRepository(database)
    repository.insert_all(
        [
            NodeDocumentRecord(
                node_type=NodeTypeDocument(
                    "node",
                    "doc",
                    "sop",
                    None,
                    "example",
                    None,
                    "Sop",
                    "Sop/example",
                    1,
                    "houdini",
                    None,
                ),
                parameters=(),
                parameter_docs=(),
                parameter_links=(),
                ports=(),
                related=(),
            )
        ]
    )
    with connect_writable(database) as connection:
        connection.execute(
            "UPDATE node_documents SET metadata_json = ? WHERE node_type = ?",
            ('{"node_type":[]}', "node"),
        )
        connection.commit()

    with pytest.raises(HouDocsError) as raised:
        repository.resolve("Sop/example")

    assert raised.value.error.code == "docs_database_error"


def _case_collision_database(tmp_path: Path) -> Path:
    from houdocs.python_docs.models import PythonDocumentRecord
    from houdocs.vex_docs.models import VexDocumentRecord

    database = tmp_path / "docs.db"
    initialize_docs_database(database)
    documents = DocumentRepository(database)
    for document_id, path in (
        ("node-fn", "hom/hou/node_.txt"),
        ("node-cls", "hom/hou/Node.txt"),
        ("vex-a", "vex/functions/Foo.txt"),
        ("vex-b", "vex/functions/foo_.txt"),
    ):
        documents.insert_document(
            Document(document_id, path, path, path.split("/", 1)[0], "22.0"), []
        )
    PythonRepository(database).insert_all(
        [
            PythonDocumentRecord("hou.node", "node-fn", None, None, "function", ()),
            PythonDocumentRecord("hou.Node", "node-cls", None, None, "class", ()),
        ]
    )
    VexRepository(database).insert_all(
        [
            VexDocumentRecord("Foo", "vex-a", (), (), None, (), None),
            VexDocumentRecord("foo", "vex-b", (), (), None, (), None),
        ]
    )
    return database


def test_hom_lookup_prefers_exact_case_for_symbols_differing_by_case(
    tmp_path: Path,
) -> None:
    repository = PythonRepository(_case_collision_database(tmp_path))

    assert repository.get("hou.node").symbol == "hou.node"
    assert repository.get("hou.Node").symbol == "hou.Node"
    with pytest.raises(HouDocsError) as caught:
        repository.get("HOU.NODE")
    assert caught.value.error.code == "hom_document_ambiguous"
    assert caught.value.error.choices == ("hou.Node", "hou.node")


def test_hom_lookup_keeps_unique_case_insensitive_fallback(tmp_path: Path) -> None:
    from houdocs.python_docs.models import PythonDocumentRecord

    database = _case_collision_database(tmp_path)
    DocumentRepository(database).insert_document(
        Document("geo", "hom/hou/Geometry.txt", "hom/hou/Geometry.txt", "hom", "22.0"),
        [],
    )
    repository = PythonRepository(database)
    repository.insert_all(
        [PythonDocumentRecord("hou.Geometry", "geo", None, None, "class", ())]
    )

    assert repository.get("hou.geometry").symbol == "hou.Geometry"


def test_vex_lookup_prefers_exact_case(tmp_path: Path) -> None:
    repository = VexRepository(_case_collision_database(tmp_path))

    assert repository.get("foo").function_name == "foo"
    assert repository.get("Foo").function_name == "Foo"
    with pytest.raises(HouDocsError) as caught:
        repository.get("FOO")
    assert caught.value.error.code == "vex_document_ambiguous"
