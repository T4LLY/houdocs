from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from houdocs.db.connection import connect_readonly, connect_writable
from houdocs.errors import HouDocsError
from houdocs.vex_docs.models import VexDocumentRecord


class VexRepository:
    def __init__(self, database: Path) -> None:
        self.database = database

    def insert_all(self, records: Sequence[VexDocumentRecord]) -> None:
        try:
            with connect_writable(self.database) as connection:
                connection.executemany(
                    """
                    INSERT INTO vex_documents(
                        function_name, document_id, signatures_json, contexts_json,
                        group_name, tags_json, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            item.function_name,
                            item.document_id,
                            json.dumps(
                                list(item.signatures),
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                            json.dumps(
                                list(item.contexts),
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                            item.group_name,
                            json.dumps(
                                list(item.tags),
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                            item.status,
                        )
                        for item in records
                    ],
                )
                connection.commit()
        except sqlite3.Error as exc:
            raise HouDocsError(
                "docs_database_error",
                f"Unable to write VEX documentation index: {self.database}",
                detail=str(exc),
            ) from exc

    def get(self, function_name: str) -> VexDocumentRecord | None:
        # An exact-case match wins; a case-insensitive fallback must be unique.
        key = function_name.strip()
        with connect_readonly(self.database) as connection:
            rows = connection.execute(
                """
                SELECT * FROM vex_documents
                WHERE lower(function_name) = lower(?)
                ORDER BY function_name = ? DESC, function_name
                """,
                (key, key),
            ).fetchall()
        if not rows:
            return None
        if len(rows) > 1 and str(rows[0]["function_name"]) != key:
            raise HouDocsError(
                "vex_document_ambiguous",
                f"VEX function name is ambiguous by case: {key}",
                choices=[str(row["function_name"]) for row in rows],
            )
        return self._record(rows[0])

    def all(self) -> list[VexDocumentRecord]:
        with connect_readonly(self.database) as connection:
            rows = connection.execute(
                "SELECT * FROM vex_documents ORDER BY function_name COLLATE NOCASE, function_name"
            ).fetchall()
        return [self._record(row) for row in rows]

    @staticmethod
    def _record(row: sqlite3.Row) -> VexDocumentRecord:
        return VexDocumentRecord(
            function_name=str(row["function_name"]),
            document_id=str(row["document_id"]),
            signatures=tuple(json.loads(row["signatures_json"] or "[]")),
            contexts=tuple(json.loads(row["contexts_json"] or "[]")),
            group_name=row["group_name"],
            tags=tuple(json.loads(row["tags_json"] or "[]")),
            status=row["status"],
        )
