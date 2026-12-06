"""Markdown ingestion utilities and optional terminal workflow."""

import hashlib
import math
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chromadb
import pymupdf
import pymupdf4llm

from bm25_index import replace_source_chunks
from config import (
    CHROMA_PATH,
    CHUNK_OVERLAP,
    CHUNK_SIZE,
    COLLECTION_NAME,
    EMBEDDING_BATCH_SIZE,
    PDF_CHUNK_OVERLAP,
    PDF_CHUNK_SIZE,
)
from embeddings import create_embeddings


def calculate_file_hash(file_name):
    """Return a stable SHA-256 hash for duplicate-file detection."""
    digest = hashlib.sha256()
    with Path(file_name).open("rb") as file_handle:
        for block in iter(lambda: file_handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _report_progress(progress_callback, percentage):
    if progress_callback is not None:
        progress_callback(percentage)


def split_markdown(text):
    """Create chunks that keep Markdown headings and nearby content together."""
    chunks = []

    # Split before each Markdown heading. The heading remains with its section.
    sections = re.split(r"(?m)(?=^#{1,6}\s)", text)

    for section in sections:
        section = section.strip()
        if not section:
            continue

        # Keep the heading available for long sections that need several chunks.
        heading = section.splitlines()[0]
        start = 0

        while start < len(section):
            # Create a chunk no longer than CHUNK_SIZE characters.
            end = min(start + CHUNK_SIZE, len(section))

            # Prefer splitting at a blank line, so paragraphs are not cut in half.
            break_point = section.rfind("\n\n", start, end)

            if break_point > start + CHUNK_SIZE // 2:
                end = break_point

            chunk = section[start:end].strip()
            if start:
                # Repeat the heading in continuation chunks to preserve context.
                chunk = f"{heading}\n{chunk}"
            chunks.append(chunk)

            if end == len(section):
                break
            # Repeat a small amount of text in the next chunk at the boundary.
            start = end - CHUNK_OVERLAP

    return chunks


def split_pdf_page(text):
    """Keep a PDF page together, splitting only unusually long pages."""
    text = text.strip()
    if not text:
        return []
    if len(text) <= PDF_CHUNK_SIZE:
        return [text]

    chunks = []
    start = 0
    while start < len(text):
        end = min(start + PDF_CHUNK_SIZE, len(text))
        break_point = text.rfind("\n\n", start, end)
        if break_point > start + PDF_CHUNK_SIZE // 2:
            end = break_point

        chunks.append(text[start:end].strip())
        if end == len(text):
            break
        start = end - PDF_CHUNK_OVERLAP

    return chunks


def _read_markdown_chunks(file_name):
    """Validate a Markdown file and return its retrieval-sized text chunks."""
    source_path = Path(file_name)

    if source_path.suffix.lower() != ".md" or not source_path.is_file():
        raise ValueError("Enter the path to an existing Markdown (.md) file.")

    chunks = split_markdown(source_path.read_text(encoding="utf-8"))
    if not chunks:
        raise ValueError("The Markdown file did not produce any chunks.")

    return source_path, chunks


def _read_pdf_chunks(file_name):
    """Convert a text-based PDF to page-aware Markdown chunks without OCR."""
    source_path = Path(file_name)
    if source_path.suffix.lower() != ".pdf" or not source_path.is_file():
        raise ValueError("Enter the path to an existing PDF (.pdf) file.")

    with pymupdf.open(source_path) as document:
        page_count = document.page_count
        text_pages = [
            page.number for page in document if page.get_text("text").strip()
        ]
        if not text_pages:
            raise ValueError(
                "This PDF has no extractable text. Scanned PDFs are not supported yet."
            )

        pages = pymupdf4llm.to_markdown(
            document,
            pages=text_pages,
            page_chunks=True,
            ignore_images=True,
            show_progress=False,
        )

    chunks = []
    page_numbers = []
    for page_index, page in zip(text_pages, pages):
        page_number = page_index + 1
        page_text = page.get("text", "").strip()
        if not page_text:
            continue

        page_chunks = split_pdf_page(page_text)
        chunks.extend(page_chunks)
        page_numbers.extend([page_number] * len(page_chunks))

    if not chunks:
        raise ValueError("The PDF text did not produce any chunks.")

    minimum_chunks = math.ceil(page_count * 0.8)
    if len(chunks) < minimum_chunks:
        raise ValueError(
            "This PDF contains scanned pages. "
            "Scanned PDFs are not supported by this feature."
        )

    return source_path, chunks, page_numbers


def _store_chunks(
    source_path,
    chunks,
    page_numbers=None,
    content_hash=None,
    source_name=None,
    progress_callback=None,
):
    """Embed prepared chunks and store them in the ChromaDB knowledge base."""
    logical_name = source_name or source_path.name
    source_type = Path(logical_name).suffix.lower().lstrip(".")

    embeddings = []
    for start in range(0, len(chunks), EMBEDDING_BATCH_SIZE):
        batch = chunks[start : start + EMBEDDING_BATCH_SIZE]
        embeddings.extend(create_embeddings(batch))
        completed = min(start + len(batch), len(chunks))
        _report_progress(
            progress_callback,
            40 + round(50 * completed / len(chunks)),
        )

    version = content_hash or "legacy"
    ids = [f"{logical_name}-{version}-{number}" for number in range(len(chunks))]
    metadata = []
    for number in range(len(chunks)):
        chunk_metadata = {
            "source_file": logical_name,
            "source_type": source_type,
            "chunk_number": number,
        }
        if content_hash is not None:
            chunk_metadata["content_hash"] = content_hash
        if page_numbers is not None:
            chunk_metadata["page_number"] = page_numbers[number]
        metadata.append(chunk_metadata)

    def store_in_chroma():
        client = chromadb.PersistentClient(path=CHROMA_PATH)
        collection = client.get_or_create_collection(name=COLLECTION_NAME)
        existing = collection.get(where={"source_file": logical_name}, include=[])
        stale_ids = [
            record_id for record_id in existing["ids"] if record_id not in ids
        ]
        collection.upsert(
            ids=ids,
            documents=chunks,
            embeddings=embeddings,
            metadatas=metadata,
        )
        if stale_ids:
            collection.delete(ids=stale_ids)
        return collection.count()

    _report_progress(progress_callback, 95)
    with ThreadPoolExecutor(max_workers=2) as executor:
        chroma_write = executor.submit(store_in_chroma)
        bm25_write = executor.submit(
            replace_source_chunks,
            logical_name,
            ids,
            chunks,
            metadata,
        )
        total_chunks = chroma_write.result()
        bm25_write.result()

    return {
        "source_file": logical_name,
        "stored_chunks": len(chunks),
        "total_chunks": total_chunks,
    }


def store_document_file(
    file_name,
    *,
    content_hash=None,
    source_name=None,
    progress_callback=None,
):
    """Store a Markdown file or a text-based PDF in the knowledge base."""
    source_path = Path(file_name)
    logical_name = source_name or source_path.name
    suffix = Path(logical_name).suffix.lower()
    if content_hash is None:
        content_hash = calculate_file_hash(source_path)

    _report_progress(progress_callback, 25)

    if suffix == ".md":
        source_path, chunks = _read_markdown_chunks(source_path)
        _report_progress(progress_callback, 40)
        return _store_chunks(
            source_path,
            chunks,
            content_hash=content_hash,
            source_name=logical_name,
            progress_callback=progress_callback,
        )
    if suffix == ".pdf":
        source_path, chunks, page_numbers = _read_pdf_chunks(source_path)
        _report_progress(progress_callback, 40)
        return _store_chunks(
            source_path,
            chunks,
            page_numbers,
            content_hash=content_hash,
            source_name=logical_name,
            progress_callback=progress_callback,
        )

    raise ValueError("Only Markdown (.md) and PDF (.pdf) files are supported.")


def store_markdown_file(file_name, chunks=None):
    """Store Markdown while preserving the original terminal helper API."""
    if chunks is None:
        return store_document_file(file_name)
    return _store_chunks(Path(file_name), chunks)


def main():
    file_name = input("Markdown file path: ").strip()
    try:
        source_path, chunks = _read_markdown_chunks(file_name)
    except ValueError as error:
        raise SystemExit(error) from None

    print(f"\nCreated {len(chunks)} chunks.")
    for number, chunk in enumerate(chunks[:2], start=1):
        print(f"\nChunk {number}:\n{chunk[:500]}\n")

    confirm = input("Store these chunks in ChromaDB? [y/N]: ").strip().lower()
    if confirm != "y":
        raise SystemExit("Nothing was stored.")

    result = store_markdown_file(source_path, chunks)
    print(f"\nStored {result['stored_chunks']} chunks in '{COLLECTION_NAME}'.")
    print(f"ChromaDB folder: {Path(CHROMA_PATH).resolve()}")
    print(f"Total stored chunks: {result['total_chunks']}")


if __name__ == "__main__":
    main()
