"""Tests for text-based PDF ingestion."""

import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pymupdf

import app as web_app
from config import PDF_CHUNK_OVERLAP, PDF_CHUNK_SIZE
from generate_embedding import (
    _read_pdf_chunks,
    _store_chunks,
    split_markdown,
    split_pdf_page,
)
from phase1_chat import retrieval_result_count


def _save_pdf(path, page_texts):
    document = pymupdf.open()
    for text in page_texts:
        page = document.new_page()
        if text:
            page.insert_text((72, 72), text)
    document.save(path)
    document.close()


def _save_image_only_pdf(path):
    document = pymupdf.open()
    page = document.new_page()
    image = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), False)
    image.clear_with(255)
    page.insert_image(pymupdf.Rect(72, 72, 172, 172), pixmap=image)
    document.save(path)
    document.close()


class _ImmediateThread:
    def __init__(self, target, args, daemon):
        self.target = target
        self.args = args

    def start(self):
        self.target(*self.args)


class PdfIngestionTests(unittest.TestCase):
    def test_existing_markdown_heading_chunking_is_unchanged(self):
        markdown = "# First\nAlpha\n\n# Second\nBeta"

        self.assertEqual(
            split_markdown(markdown),
            ["# First\nAlpha", "# Second\nBeta"],
        )

    def test_pdf_headings_stay_together_on_a_normal_page(self):
        page = "# Practice\n\n## 01 First question\n\n## 02 Second question"

        self.assertEqual(split_pdf_page(page), [page])

    def test_unusually_long_pdf_page_uses_character_overlap(self):
        page = "A" * (PDF_CHUNK_SIZE + 500)

        chunks = split_pdf_page(page)

        self.assertEqual(len(chunks), 2)
        self.assertEqual(chunks[0][-PDF_CHUNK_OVERLAP:], chunks[1][:PDF_CHUNK_OVERLAP])

    def test_text_pdf_is_converted_to_page_aware_chunks(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pdf_path = Path(temp_dir) / "handbook.pdf"
            _save_pdf(
                pdf_path,
                [
                    "Employee Handbook\nAnnual leave is 20 days.",
                    "Notice period is 60 days.",
                ],
            )

            source_path, chunks, page_numbers = _read_pdf_chunks(pdf_path)

            self.assertEqual(source_path, pdf_path)
            self.assertIn("Annual leave is 20 days.", "\n".join(chunks))
            self.assertIn("Notice period is 60 days.", "\n".join(chunks))
            self.assertEqual(page_numbers, [1, 2])

    def test_pdf_without_extractable_text_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pdf_path = Path(temp_dir) / "scanned.pdf"
            _save_image_only_pdf(pdf_path)

            with self.assertRaisesRegex(ValueError, "Scanned PDFs are not supported"):
                _read_pdf_chunks(pdf_path)

    def test_pdf_is_rejected_when_chunks_are_below_eighty_percent_of_pages(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pdf_path = Path(temp_dir) / "partially-scanned.pdf"
            _save_pdf(pdf_path, [f"Text page {number}" for number in range(7)] + [""] * 3)

            with self.assertRaisesRegex(ValueError, "contains scanned pages"):
                _read_pdf_chunks(pdf_path)

    def test_pdf_is_accepted_at_eighty_percent_chunk_boundary(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pdf_path = Path(temp_dir) / "supported.pdf"
            _save_pdf(pdf_path, [f"Text page {number}" for number in range(8)] + [""] * 2)

            _, chunks, page_numbers = _read_pdf_chunks(pdf_path)

            self.assertEqual(len(chunks), 8)
            self.assertEqual(page_numbers, list(range(1, 9)))

    def test_web_upload_accepts_pdf(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            stored_files = []

            def fake_store(file_path, **options):
                stored_files.append(Path(file_path))
                options["progress_callback"](95)
                return {"source_file": "handbook.pdf"}

            with (
                patch.object(web_app, "UPLOAD_FOLDER", temp_dir),
                patch.object(web_app, "store_document_file", side_effect=fake_store),
                patch.object(web_app, "_find_duplicate_source", return_value=None),
                patch.object(web_app, "knowledge_base_status", return_value=[]),
                patch.object(web_app.threading, "Thread", _ImmediateThread),
            ):
                client = web_app.app.test_client()
                home_response = client.get("/")
                response = client.post(
                    "/upload",
                    data={
                        "knowledge_file": (
                            io.BytesIO(b"%PDF-1.7 test"),
                            "handbook.pdf",
                        )
                    },
                    content_type="multipart/form-data",
                )
                status_response = client.get(
                    f"/upload/status/{response.get_json()['job_id']}"
                )

            self.assertEqual(home_response.status_code, 200)
            self.assertIn(b"application/pdf", home_response.data)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(status_response.get_json()["status"], "completed")
            self.assertEqual(len(stored_files), 1)
            self.assertTrue((Path(temp_dir) / "handbook.pdf").is_file())

    def test_web_upload_displays_scanned_pdf_error(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            error = ValueError(
                "This PDF contains scanned pages. "
                "Scanned PDFs are not supported by this feature."
            )
            with (
                patch.object(web_app, "UPLOAD_FOLDER", temp_dir),
                patch.object(web_app, "store_document_file", side_effect=error),
                patch.object(web_app, "_find_duplicate_source", return_value=None),
                patch.object(web_app, "knowledge_base_status", return_value=[]),
                patch.object(web_app.threading, "Thread", _ImmediateThread),
            ):
                client = web_app.app.test_client()
                response = client.post(
                    "/upload",
                    data={
                        "knowledge_file": (
                            io.BytesIO(b"%PDF-1.7 scanned"),
                            "scanned.pdf",
                        )
                    },
                    content_type="multipart/form-data",
                )
                status_response = client.get(
                    f"/upload/status/{response.get_json()['job_id']}"
                )
                home_response = client.get("/")

            self.assertEqual(response.status_code, 202)
            self.assertEqual(status_response.get_json()["status"], "error")
            self.assertIn(
                "Scanned PDFs are not supported",
                status_response.get_json()["message"],
            )
            self.assertIn(b"Scanned PDFs are not supported", home_response.data)

    def test_exact_duplicate_skips_embedding_and_is_selected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(web_app, "UPLOAD_FOLDER", temp_dir),
                patch.object(
                    web_app, "_find_duplicate_source", return_value="existing.pdf"
                ),
                patch.object(web_app, "store_document_file") as store_mock,
            ):
                client = web_app.app.test_client()
                with client.session_transaction() as browser_session:
                    browser_session["selected_sources"] = []
                response = client.post(
                    "/upload",
                    data={
                        "knowledge_file": (io.BytesIO(b"same content"), "copy.pdf")
                    },
                    content_type="multipart/form-data",
                )
                with client.session_transaction() as browser_session:
                    selected_sources = browser_session["selected_sources"]

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["status"], "duplicate")
            self.assertIn("File already exists", response.get_json()["message"])
            self.assertEqual(selected_sources, ["existing.pdf"])
            store_mock.assert_not_called()

    def test_same_name_with_different_content_requires_confirmation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(web_app, "UPLOAD_FOLDER", temp_dir),
                patch.object(web_app, "_find_duplicate_source", return_value=None),
                patch.object(
                    web_app, "knowledge_base_status", return_value=["handbook.pdf"]
                ),
                patch.object(web_app, "store_document_file") as store_mock,
            ):
                response = web_app.app.test_client().post(
                    "/upload",
                    data={
                        "knowledge_file": (io.BytesIO(b"new content"), "handbook.pdf")
                    },
                    content_type="multipart/form-data",
                )

            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.get_json()["status"], "conflict")
            store_mock.assert_not_called()

    def test_confirmed_replacement_updates_file_after_processing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            final_path = Path(temp_dir) / "handbook.pdf"
            final_path.write_bytes(b"old content")

            def fake_store(_file_path, **options):
                options["progress_callback"](95)
                return {"source_file": "handbook.pdf"}

            with (
                patch.object(web_app, "UPLOAD_FOLDER", temp_dir),
                patch.object(web_app, "_find_duplicate_source", return_value=None),
                patch.object(
                    web_app, "knowledge_base_status", return_value=["handbook.pdf"]
                ),
                patch.object(web_app, "store_document_file", side_effect=fake_store),
                patch.object(web_app.threading, "Thread", _ImmediateThread),
            ):
                client = web_app.app.test_client()
                response = client.post(
                    "/upload",
                    data={
                        "knowledge_file": (io.BytesIO(b"new content"), "handbook.pdf"),
                        "replace": "true",
                    },
                    content_type="multipart/form-data",
                )
                status_response = client.get(
                    f"/upload/status/{response.get_json()['job_id']}"
                )

            self.assertEqual(status_response.get_json()["status"], "completed")
            self.assertEqual(final_path.read_bytes(), b"new content")

    def test_failed_replacement_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            final_path = Path(temp_dir) / "handbook.pdf"
            final_path.write_bytes(b"old content")

            with (
                patch.object(web_app, "UPLOAD_FOLDER", temp_dir),
                patch.object(web_app, "_find_duplicate_source", return_value=None),
                patch.object(
                    web_app, "knowledge_base_status", return_value=["handbook.pdf"]
                ),
                patch.object(
                    web_app,
                    "store_document_file",
                    side_effect=ValueError("processing failed"),
                ),
                patch.object(web_app.threading, "Thread", _ImmediateThread),
            ):
                client = web_app.app.test_client()
                response = client.post(
                    "/upload",
                    data={
                        "knowledge_file": (io.BytesIO(b"bad content"), "handbook.pdf"),
                        "replace": "true",
                    },
                    content_type="multipart/form-data",
                )
                status_response = client.get(
                    f"/upload/status/{response.get_json()['job_id']}"
                )

            self.assertEqual(status_response.get_json()["status"], "error")
            self.assertEqual(final_path.read_bytes(), b"old content")

    def test_delete_source_removes_both_indexes_file_and_selection(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_file = "handbook.pdf"
            uploaded_path = Path(temp_dir) / source_file
            uploaded_path.write_bytes(b"stored document")
            collection = MagicMock()
            collection.get.return_value = {"ids": ["handbook-0", "handbook-1"]}
            client = MagicMock()
            client.get_collection.return_value = collection

            with (
                patch.object(web_app, "UPLOAD_FOLDER", temp_dir),
                patch.object(
                    web_app,
                    "knowledge_base_status",
                    return_value=[source_file, "other.pdf"],
                ),
                patch.object(
                    web_app.chromadb,
                    "PersistentClient",
                    return_value=client,
                ),
                patch.object(web_app, "delete_source_chunks") as bm25_delete,
            ):
                browser = web_app.app.test_client()
                with browser.session_transaction() as browser_session:
                    browser_session["selected_sources"] = [source_file, "other.pdf"]
                response = browser.post(
                    "/sources/delete",
                    data={"source_file": source_file},
                )
                with browser.session_transaction() as browser_session:
                    selected_sources = browser_session["selected_sources"]

            self.assertEqual(response.status_code, 302)
            collection.delete.assert_called_once_with(
                ids=["handbook-0", "handbook-1"]
            )
            bm25_delete.assert_called_once_with(source_file)
            self.assertFalse(uploaded_path.exists())
            self.assertEqual(selected_sources, ["other.pdf"])

    def test_source_list_displays_delete_control(self):
        with patch.object(
            web_app,
            "knowledge_base_status",
            return_value=["handbook.pdf"],
        ):
            response = web_app.app.test_client().get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'action="/sources/delete"', response.data)
        self.assertIn(b'aria-label="Delete handbook.pdf"', response.data)

    def test_embedding_progress_uses_real_batches(self):
        collection = MagicMock()
        collection.count.return_value = 17
        collection.get.return_value = {"ids": []}
        client = MagicMock()
        client.get_or_create_collection.return_value = collection
        progress = []
        chunks = [f"chunk {number}" for number in range(17)]

        with (
            patch("generate_embedding.create_embeddings") as create_mock,
            patch("generate_embedding.chromadb.PersistentClient", return_value=client),
            patch("generate_embedding.replace_source_chunks") as bm25_mock,
        ):
            create_mock.side_effect = lambda batch: [[0.0]] * len(batch)
            result = _store_chunks(
                Path("handbook.md"),
                chunks,
                content_hash="abc123",
                progress_callback=progress.append,
            )

        self.assertEqual(create_mock.call_count, 3)
        self.assertEqual(progress[-2:], [90, 95])
        self.assertEqual(result["stored_chunks"], 17)
        stored_metadata = collection.upsert.call_args.kwargs["metadatas"]
        self.assertTrue(all(item["content_hash"] == "abc123" for item in stored_metadata))
        bm25_mock.assert_called_once()

    def test_chroma_and_bm25_writes_run_in_parallel(self):
        write_barrier = threading.Barrier(2, timeout=2)
        collection = MagicMock()
        collection.get.return_value = {"ids": []}
        collection.count.return_value = 1
        collection.upsert.side_effect = lambda **_options: write_barrier.wait()
        client = MagicMock()
        client.get_or_create_collection.return_value = collection

        with (
            patch("generate_embedding.create_embeddings", return_value=[[0.0]]),
            patch("generate_embedding.chromadb.PersistentClient", return_value=client),
            patch(
                "generate_embedding.replace_source_chunks",
                side_effect=lambda *_arguments: write_barrier.wait(),
            ) as bm25_mock,
        ):
            _store_chunks(
                Path("parallel.pdf"),
                ["one chunk"],
                content_hash="parallel-hash",
            )

        collection.upsert.assert_called_once()
        bm25_mock.assert_called_once()

    def test_failed_chroma_upsert_does_not_delete_existing_chunks(self):
        collection = MagicMock()
        collection.get.return_value = {"ids": ["handbook.md-old-0"]}
        collection.upsert.side_effect = RuntimeError("write failed")
        client = MagicMock()
        client.get_or_create_collection.return_value = collection

        with (
            patch("generate_embedding.create_embeddings", return_value=[[0.0]]),
            patch("generate_embedding.chromadb.PersistentClient", return_value=client),
            patch("generate_embedding.replace_source_chunks"),
            self.assertRaisesRegex(RuntimeError, "write failed"),
        ):
            _store_chunks(
                Path("handbook.md"),
                ["new chunk"],
                content_hash="new-hash",
            )

        collection.delete.assert_not_called()

    def test_pdf_only_retrieval_uses_six_results(self):
        self.assertEqual(retrieval_result_count(["handbook.pdf"]), 6)

    def test_markdown_and_mixed_retrieval_stay_at_three_results(self):
        self.assertEqual(retrieval_result_count(None), 3)
        self.assertEqual(retrieval_result_count(["handbook.md"]), 3)
        self.assertEqual(retrieval_result_count(["handbook.pdf", "notes.md"]), 3)


if __name__ == "__main__":
    unittest.main()
