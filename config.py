"""Central settings for Ollama RAG Chat."""

OLLAMA_CHAT_URL = "http://localhost:11434/api/chat"
EMBED_URL = "http://localhost:11434/api/embed"

CHAT_MODEL = "llama3.2:3b"
EMBEDDING_MODEL = "embeddinggemma"
EMBEDDING_BATCH_SIZE = 8

CHROMA_PATH = "chroma_data"
COLLECTION_NAME = "knowledge_base"
BM25_PATH = "bm25_index.db"

CHUNK_SIZE = 1200
CHUNK_OVERLAP = 150

# PDF pages stay together unless one page is unusually long.
PDF_CHUNK_SIZE = 3000
PDF_CHUNK_OVERLAP = 300
PDF_RETRIEVAL_RESULTS = 6

# Hybrid retrieval and local reranking defaults used by the CLI debugger.
BM25_RETRIEVAL_RESULTS = 10
RERANKER_MODEL = "cross-encoder/ms-marco-MiniLM-L6-v2"
RERANKED_RESULTS = 3
RERANKER_MIN_SCORE = 0.5

EXIT_COMMANDS = {"exit", "quit"}

UPLOAD_FOLDER = "uploads"
MAX_UPLOAD_SIZE = 5 * 1024 * 1024  # 5 MB
WEB_HOST = "127.0.0.1"
WEB_PORT = 5000
WEB_DEBUG = False
