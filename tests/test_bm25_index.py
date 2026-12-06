"""Tests for the local SQLite FTS5 BM25 index."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from bm25_index import (
    bm25_source_counts,
    delete_source_chunks,
    replace_source_chunks,
    search_bm25,
)
from generate_embedding import _store_chunks


class Bm25IndexTests(unittest.TestCase):
    def test_document_storage_writes_the_same_chunks_to_chroma_and_bm25(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "bm25_index.db"
            collection = MagicMock()
            collection.get.return_value = {"ids": []}
            collection.count.return_value = 2
            client = MagicMock()
            client.get_or_create_collection.return_value = collection

            def store_bm25(source_file, chunk_ids, chunks, metadatas):
                replace_source_chunks(
                    source_file,
                    chunk_ids,
                    chunks,
                    metadatas,
                    database_path,
                )

            with (
                patch(
                    "generate_embedding.chromadb.PersistentClient",
                    return_value=client,
                ),
                patch(
                    "generate_embedding.create_embeddings",
                    return_value=[[0.1, 0.2], [0.2, 0.1]],
                ),
                patch(
                    "generate_embedding.replace_source_chunks",
                    side_effect=store_bm25,
                ),
            ):
                _store_chunks(
                    Path("new-file.pdf"),
                    ["first page", "second page"],
                    page_numbers=[1, 2],
                    content_hash="new-hash",
                )

            self.assertEqual(len(collection.upsert.call_args.kwargs["ids"]), 2)
            self.assertEqual(
                bm25_source_counts(database_path),
                {"new-file.pdf": 2},
            )

    def test_chunks_are_stored_and_ranked_by_exact_terms(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "bm25_index.db"
            chunks = [
                "Python introduction and variables.",
                "Level 1 contains Python string questions.",
            ]
            metadatas = [
                {
                    "source_file": "practice.pdf",
                    "source_type": "pdf",
                    "chunk_number": 0,
                    "page_number": 1,
                },
                {
                    "source_file": "practice.pdf",
                    "source_type": "pdf",
                    "chunk_number": 1,
                    "page_number": 2,
                },
            ]

            replace_source_chunks(
                "practice.pdf",
                ["practice-0", "practice-1"],
                chunks,
                metadatas,
                database_path,
            )
            results = search_bm25(
                "Level 1 questions",
                ["practice.pdf"],
                database_path=database_path,
            )

            self.assertEqual(results[0]["chunk_id"], "practice-1")
            self.assertEqual(results[0]["page_number"], 2)
            self.assertEqual(bm25_source_counts(database_path), {"practice.pdf": 2})

    def test_replacing_a_source_removes_its_old_chunks_only(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "bm25_index.db"
            replace_source_chunks(
                "first.md",
                ["first-old"],
                ["outdated keyword"],
                [{"source_file": "first.md", "chunk_number": 0}],
                database_path,
            )
            replace_source_chunks(
                "second.md",
                ["second-0"],
                ["unchanged material"],
                [{"source_file": "second.md", "chunk_number": 0}],
                database_path,
            )
            replace_source_chunks(
                "first.md",
                ["first-new"],
                ["replacement keyword"],
                [{"source_file": "first.md", "chunk_number": 0}],
                database_path,
            )

            self.assertEqual(search_bm25("outdated", database_path=database_path), [])
            self.assertEqual(
                search_bm25("replacement", database_path=database_path)[0]["chunk_id"],
                "first-new",
            )
            self.assertEqual(
                bm25_source_counts(database_path),
                {"first.md": 1, "second.md": 1},
            )

    def test_deleting_a_source_keeps_other_bm25_chunks(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "bm25_index.db"
            for source_file in ("delete-me.pdf", "keep-me.pdf"):
                replace_source_chunks(
                    source_file,
                    [f"{source_file}-0"],
                    ["shared text"],
                    [{"source_file": source_file, "chunk_number": 0}],
                    database_path,
                )

            delete_source_chunks("delete-me.pdf", database_path)

            self.assertEqual(
                bm25_source_counts(database_path),
                {"keep-me.pdf": 1},
            )

    def test_search_respects_selected_sources(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "bm25_index.db"
            for source_file in ("first.md", "second.md"):
                replace_source_chunks(
                    source_file,
                    [f"{source_file}-0"],
                    ["shared keyword"],
                    [{"source_file": source_file, "chunk_number": 0}],
                    database_path,
                )

            results = search_bm25(
                "shared",
                ["second.md"],
                database_path=database_path,
            )

            self.assertEqual([result["source_file"] for result in results], ["second.md"])


if __name__ == "__main__":
    unittest.main()
