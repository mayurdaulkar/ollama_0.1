"""Persistent BM25 keyword index backed by SQLite FTS5."""

import re
import sqlite3
from collections import Counter
from pathlib import Path

import chromadb

from config import BM25_PATH, CHROMA_PATH, COLLECTION_NAME


TABLE_NAME = "document_chunks"


def _connect(database_path=BM25_PATH):
    """Open the local BM25 database and create its FTS5 table when needed."""
    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS {TABLE_NAME} USING fts5(
            chunk_id UNINDEXED,
            chunk_text,
            source_file UNINDEXED,
            source_type UNINDEXED,
            chunk_number UNINDEXED,
            page_number UNINDEXED,
            content_hash UNINDEXED,
            tokenize='unicode61'
        )
        """
    )
    connection.commit()
    return connection


def _chunk_row(chunk_id, chunk_text, metadata):
    return (
        chunk_id,
        chunk_text,
        metadata["source_file"],
        metadata.get("source_type"),
        metadata.get("chunk_number"),
        metadata.get("page_number"),
        metadata.get("content_hash"),
    )


def replace_source_chunks(
    source_file,
    chunk_ids,
    chunks,
    metadatas,
    database_path=BM25_PATH,
):
    """Replace all BM25 rows belonging to one uploaded source."""
    if not (len(chunk_ids) == len(chunks) == len(metadatas)):
        raise ValueError("BM25 chunk IDs, texts, and metadata must have equal lengths.")

    rows = [
        _chunk_row(chunk_id, chunk_text, metadata)
        for chunk_id, chunk_text, metadata in zip(chunk_ids, chunks, metadatas)
    ]
    connection = _connect(database_path)
    try:
        with connection:
            connection.execute(
                f"DELETE FROM {TABLE_NAME} WHERE source_file = ?",
                (source_file,),
            )
            connection.executemany(
                f"""
                INSERT INTO {TABLE_NAME}(
                    chunk_id,
                    chunk_text,
                    source_file,
                    source_type,
                    chunk_number,
                    page_number,
                    content_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
    finally:
        connection.close()


def delete_source_chunks(source_file, database_path=BM25_PATH):
    """Delete every BM25 chunk belonging to one source file."""
    connection = _connect(database_path)
    try:
        with connection:
            cursor = connection.execute(
                f"DELETE FROM {TABLE_NAME} WHERE source_file = ?",
                (source_file,),
            )
        return cursor.rowcount
    finally:
        connection.close()


def search_bm25(query, source_files=None, limit=10, database_path=BM25_PATH):
    """Return chunks ranked by exact-term relevance without changing chat retrieval."""
    terms = re.findall(r"\w+", query, flags=re.UNICODE)
    if not terms or limit <= 0:
        return []

    # Quoting tokens prevents user punctuation from becoming FTS5 query syntax.
    match_query = " OR ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms)
    conditions = [f"{TABLE_NAME} MATCH ?"]
    parameters = [match_query]

    if source_files:
        placeholders = ", ".join("?" for _ in source_files)
        conditions.append(f"source_file IN ({placeholders})")
        parameters.extend(source_files)
    parameters.append(limit)
    connection = _connect(database_path)
    try:
        rows = connection.execute(
            f"""
            SELECT
                chunk_id,
                chunk_text,
                source_file,
                source_type,
                chunk_number,
                page_number,
                content_hash,
                bm25({TABLE_NAME}) AS score
            FROM {TABLE_NAME}
            WHERE {' AND '.join(conditions)}
            ORDER BY score ASC
            LIMIT ?
            """,
            parameters,
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def bm25_source_counts(database_path=BM25_PATH):
    """Return the number of BM25 rows stored for each source file."""
    connection = _connect(database_path)
    try:
        rows = connection.execute(
            f"SELECT source_file FROM {TABLE_NAME}"
        ).fetchall()
        return dict(sorted(Counter(row["source_file"] for row in rows).items()))
    finally:
        connection.close()


def sync_bm25_from_chroma(
    chroma_path=CHROMA_PATH,
    collection_name=COLLECTION_NAME,
    database_path=BM25_PATH,
):
    """Rebuild BM25 from the chunks already present in the Chroma collection."""
    collection = chromadb.PersistentClient(path=chroma_path).get_collection(
        name=collection_name
    )
    records = collection.get(include=["documents", "metadatas"])
    rows = [
        _chunk_row(chunk_id, chunk_text, metadata)
        for chunk_id, chunk_text, metadata in zip(
            records["ids"], records["documents"], records["metadatas"]
        )
    ]

    connection = _connect(database_path)
    try:
        with connection:
            connection.execute(f"DELETE FROM {TABLE_NAME}")
            connection.executemany(
                f"""
                INSERT INTO {TABLE_NAME}(
                    chunk_id,
                    chunk_text,
                    source_file,
                    source_type,
                    chunk_number,
                    page_number,
                    content_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
    finally:
        connection.close()

    return bm25_source_counts(database_path)


if __name__ == "__main__":
    counts = sync_bm25_from_chroma()
    print(f"Stored {sum(counts.values())} chunks in {Path(BM25_PATH).resolve()}")
    for source_file, count in counts.items():
        print(f"- {source_file}: {count}")
