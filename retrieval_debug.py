"""Inspect hybrid retrieval and reranking against the existing knowledge base."""

import argparse
import sys
from pathlib import Path
from time import perf_counter

import chromadb

from bm25_index import search_bm25
from config import (
    BM25_RETRIEVAL_RESULTS,
    CHROMA_PATH,
    COLLECTION_NAME,
    EXIT_COMMANDS,
    PDF_RETRIEVAL_RESULTS,
    RERANKED_RESULTS,
    RERANKER_MIN_SCORE,
    RERANKER_MODEL,
)
from embeddings import create_embeddings


def get_arguments():
    parser = argparse.ArgumentParser(
        description="Show ChromaDB, BM25, and reranker results for test queries."
    )
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        help="Knowledge source to search. Repeat this option to select multiple sources.",
    )
    parser.add_argument(
        "--full-text",
        action="store_true",
        help="Print complete chunks instead of short previews.",
    )
    return parser.parse_args()


def available_sources(collection):
    records = collection.get(include=["metadatas"])
    return sorted(
        {
            metadata["source_file"]
            for metadata in records["metadatas"]
            if metadata and metadata.get("source_file")
        }
    )


def select_sources(source_files, requested_sources):
    """Use command-line sources or ask once which existing sources to search."""
    if requested_sources:
        missing = sorted(set(requested_sources) - set(source_files))
        if missing:
            raise ValueError(f"Unknown knowledge source(s): {', '.join(missing)}")
        return list(dict.fromkeys(requested_sources))

    print("\nAvailable knowledge sources:")
    for number, source_file in enumerate(source_files, start=1):
        print(f"  {number}. {source_file}")

    while True:
        choice = input(
            "\nSelect source numbers separated by commas (Enter selects all): "
        ).strip()
        if not choice:
            return source_files
        try:
            indexes = [int(value.strip()) - 1 for value in choice.split(",")]
            if not indexes or any(index < 0 or index >= len(source_files) for index in indexes):
                raise ValueError
        except ValueError:
            print("Enter valid source numbers, for example: 1 or 1,3")
            continue
        return list(dict.fromkeys(source_files[index] for index in indexes))


def chroma_limit(selected_sources):
    if selected_sources and all(
        Path(source).suffix.lower() == ".pdf" for source in selected_sources
    ):
        return PDF_RETRIEVAL_RESULTS
    return 3


def search_chroma(collection, query, selected_sources):
    """Return normalized Chroma candidates for the selected sources."""
    where = {"source_file": {"$in": selected_sources}}
    matching_count = len(collection.get(where=where, include=[])["ids"])
    if matching_count == 0:
        return []

    result = collection.query(
        query_embeddings=create_embeddings([query]),
        n_results=min(chroma_limit(selected_sources), matching_count),
        where=where,
        include=["documents", "metadatas", "distances"],
    )
    return [
        {
            "chunk_id": chunk_id,
            "chunk_text": chunk_text,
            "metadata": metadata,
            "chroma_rank": rank,
            "chroma_distance": distance,
            "bm25_rank": None,
            "bm25_score": None,
            "retrievers": ["Chroma"],
        }
        for rank, (chunk_id, chunk_text, metadata, distance) in enumerate(
            zip(
                result["ids"][0],
                result["documents"][0],
                result["metadatas"][0],
                result["distances"][0],
            ),
            start=1,
        )
    ]


def normalize_bm25_results(query, selected_sources):
    rows = search_bm25(
        query,
        source_files=selected_sources,
        limit=BM25_RETRIEVAL_RESULTS,
    )
    return [
        {
            "chunk_id": row["chunk_id"],
            "chunk_text": row["chunk_text"],
            "metadata": {
                "source_file": row["source_file"],
                "source_type": row["source_type"],
                "chunk_number": row["chunk_number"],
                "page_number": row["page_number"],
            },
            "chroma_rank": None,
            "chroma_distance": None,
            "bm25_rank": rank,
            "bm25_score": row["score"],
            "retrievers": ["BM25"],
        }
        for rank, row in enumerate(rows, start=1)
    ]


def merge_candidates(chroma_candidates, bm25_candidates):
    """Deduplicate identical chunks while preserving both retrieval scores."""
    merged = {}
    for candidate in chroma_candidates + bm25_candidates:
        chunk_id = candidate["chunk_id"]
        if chunk_id not in merged:
            merged[chunk_id] = candidate.copy()
            merged[chunk_id]["retrievers"] = candidate["retrievers"].copy()
            continue

        existing = merged[chunk_id]
        if candidate["chroma_rank"] is not None:
            existing["chroma_rank"] = candidate["chroma_rank"]
            existing["chroma_distance"] = candidate["chroma_distance"]
        if candidate["bm25_rank"] is not None:
            existing["bm25_rank"] = candidate["bm25_rank"]
            existing["bm25_score"] = candidate["bm25_score"]
        for retriever in candidate["retrievers"]:
            if retriever not in existing["retrievers"]:
                existing["retrievers"].append(retriever)
    return list(merged.values())


def load_reranker():
    try:
        import torch
        from sentence_transformers import CrossEncoder
    except ImportError as error:
        raise RuntimeError(
            "The reranker dependency is missing. Run: "
            "python -m pip install -r requirements.txt"
        ) from error
    options = {"activation_fn": torch.nn.Sigmoid()}
    try:
        # Avoid remote update checks after the model has been downloaded once.
        return CrossEncoder(RERANKER_MODEL, local_files_only=True, **options)
    except OSError:
        # The first run downloads and caches the model for later offline use.
        return CrossEncoder(RERANKER_MODEL, **options)


def rerank_candidates(query, candidates, reranker):
    """Score direct query/chunk text pairs and return highest scores first."""
    if not candidates:
        return []
    pairs = [(query, candidate["chunk_text"]) for candidate in candidates]
    scores = reranker.predict(pairs, show_progress_bar=False)
    ranked = []
    for candidate, score in zip(candidates, scores):
        ranked_candidate = candidate.copy()
        ranked_candidate["reranker_score"] = float(score)
        ranked.append(ranked_candidate)
    return sorted(ranked, key=lambda candidate: candidate["reranker_score"], reverse=True)


def select_final_chunks(ranked_candidates):
    """Keep up to three relevant chunks, always retaining the best candidate."""
    relevant = [
        candidate
        for candidate in ranked_candidates
        if candidate["reranker_score"] >= RERANKER_MIN_SCORE
    ]
    if relevant:
        return relevant[:RERANKED_RESULTS]
    return ranked_candidates[:1]


def chunk_location(candidate):
    metadata = candidate["metadata"]
    page = metadata.get("page_number")
    chunk = metadata.get("chunk_number")
    details = [metadata.get("source_file", "unknown source")]
    if page is not None:
        details.append(f"page {page}")
    if chunk is not None:
        details.append(f"chunk {chunk}")
    return " | ".join(details)


def text_preview(text, full_text=False, width=280):
    cleaned = " ".join(text.split())
    if full_text or len(cleaned) <= width:
        return cleaned
    return f"{cleaned[:width].rstrip()}..."


def print_candidates(title, candidates, score_label, score_key, full_text=False):
    print(f"\n{title} ({len(candidates)} chunks)")
    if not candidates:
        print("  No matching chunks.")
        return
    for rank, candidate in enumerate(candidates, start=1):
        score = candidate.get(score_key)
        formatted_score = "n/a" if score is None else f"{score:.6f}"
        print(f"\n  #{rank} {chunk_location(candidate)}")
        print(f"     {score_label}: {formatted_score}")
        print(f"     {text_preview(candidate['chunk_text'], full_text)}")


def run_query(collection, reranker, query, selected_sources, full_text=False):
    total_start = perf_counter()

    print("\n[1/4] Searching ChromaDB vectors...")
    start = perf_counter()
    chroma_candidates = search_chroma(collection, query, selected_sources)
    print_candidates(
        "ChromaDB ranking",
        chroma_candidates,
        "distance (lower is better)",
        "chroma_distance",
        full_text,
    )
    print(f"  ChromaDB time: {perf_counter() - start:.3f}s")

    print("\n[2/4] Searching the BM25 keyword index...")
    start = perf_counter()
    bm25_candidates = normalize_bm25_results(query, selected_sources)
    print_candidates(
        "BM25 ranking",
        bm25_candidates,
        "BM25 score (lower is better)",
        "bm25_score",
        full_text,
    )
    print(f"  BM25 time: {perf_counter() - start:.3f}s")

    print("\n[3/4] Merging and removing duplicate chunk IDs...")
    candidates = merge_candidates(chroma_candidates, bm25_candidates)
    print(
        f"  {len(chroma_candidates)} Chroma + {len(bm25_candidates)} BM25 "
        f"results became {len(candidates)} unique candidates."
    )

    print("\n[4/4] Reranking direct query/chunk text pairs...")
    start = perf_counter()
    ranked = rerank_candidates(query, candidates, reranker)
    print_candidates(
        "Reranker ranking",
        ranked,
        "reranker score (higher is better)",
        "reranker_score",
        full_text,
    )
    print(f"  Reranker time: {perf_counter() - start:.3f}s")

    final_chunks = select_final_chunks(ranked)
    print_candidates(
        (
            "Final chunks that would be sent to Ollama "
            f"(up to {RERANKED_RESULTS}, minimum score {RERANKER_MIN_SCORE})"
        ),
        final_chunks,
        "reranker score",
        "reranker_score",
        full_text,
    )
    print(f"\nTotal retrieval time: {perf_counter() - total_start:.3f}s")


def main():
    arguments = get_arguments()
    try:
        collection = chromadb.PersistentClient(path=CHROMA_PATH).get_collection(
            name=COLLECTION_NAME
        )
        source_files = available_sources(collection)
        if not source_files:
            raise RuntimeError("The knowledge base does not contain any sources.")
        selected_sources = select_sources(source_files, arguments.source)

        print("\nSelected knowledge sources:")
        for source_file in selected_sources:
            print(f"  - {source_file}")

        print(f"\nLoading local reranker: {RERANKER_MODEL}")
        reranker = load_reranker()
        print("Reranker ready. Type a query, or type exit/quit to stop.")
    except (RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    while True:
        try:
            query = input("\nQuery: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye.")
            return 0
        if not query:
            continue
        if query.lower() in EXIT_COMMANDS:
            print("Goodbye.")
            return 0
        try:
            run_query(
                collection,
                reranker,
                query,
                selected_sources,
                full_text=arguments.full_text,
            )
        except Exception as error:
            print(f"Error: {error}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
