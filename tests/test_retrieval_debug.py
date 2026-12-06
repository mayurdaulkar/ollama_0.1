from retrieval_debug import merge_candidates, rerank_candidates, select_final_chunks


def candidate(chunk_id, retriever, rank, score):
    result = {
        "chunk_id": chunk_id,
        "chunk_text": f"Text for {chunk_id}",
        "metadata": {"source_file": "example.pdf", "page_number": 1},
        "chroma_rank": None,
        "chroma_distance": None,
        "bm25_rank": None,
        "bm25_score": None,
        "retrievers": [retriever],
    }
    if retriever == "Chroma":
        result["chroma_rank"] = rank
        result["chroma_distance"] = score
    else:
        result["bm25_rank"] = rank
        result["bm25_score"] = score
    return result


def test_merge_candidates_combines_duplicate_retrieval_details():
    chroma = [candidate("shared", "Chroma", 1, 0.25)]
    bm25 = [
        candidate("shared", "BM25", 2, -1.5),
        candidate("keyword-only", "BM25", 1, -2.0),
    ]

    merged = merge_candidates(chroma, bm25)

    assert len(merged) == 2
    shared = next(row for row in merged if row["chunk_id"] == "shared")
    assert shared["retrievers"] == ["Chroma", "BM25"]
    assert shared["chroma_rank"] == 1
    assert shared["bm25_rank"] == 2


def test_rerank_candidates_orders_highest_score_first():
    class FakeReranker:
        def predict(self, pairs, show_progress_bar=False):
            assert len(pairs) == 2
            assert show_progress_bar is False
            return [0.2, 0.9]

    candidates = [
        candidate("first", "Chroma", 1, 0.1),
        candidate("second", "BM25", 1, -1.0),
    ]

    ranked = rerank_candidates("question", candidates, FakeReranker())

    assert [row["chunk_id"] for row in ranked] == ["second", "first"]
    assert ranked[0]["reranker_score"] == 0.9


def test_select_final_chunks_removes_low_scores():
    ranked = [
        {"chunk_id": "relevant", "reranker_score": 0.95},
        {"chunk_id": "weak", "reranker_score": 0.2},
    ]

    selected = select_final_chunks(ranked)

    assert [row["chunk_id"] for row in selected] == ["relevant"]


def test_select_final_chunks_keeps_best_when_all_scores_are_low():
    ranked = [
        {"chunk_id": "best", "reranker_score": 0.4},
        {"chunk_id": "worse", "reranker_score": 0.1},
    ]

    selected = select_final_chunks(ranked)

    assert [row["chunk_id"] for row in selected] == ["best"]
