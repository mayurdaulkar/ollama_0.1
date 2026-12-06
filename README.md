# Ollama RAG Chat

A local multi-source RAG chatbot built with Ollama, Flask, and ChromaDB. Upload
Markdown files, select which sources to search, and chat with answers grounded
in the selected documents.

## Requirements

- Python 3.10 or newer
- [Ollama](https://ollama.com/) running locally
- `llama3.2:3b` for chat
- `embeddinggemma` for embeddings

## Setup

Create and activate a virtual environment, then install the dependencies:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Download the required Ollama models:

```powershell
ollama pull llama3.2:3b
ollama pull embeddinggemma
```

## Run

Make sure Ollama is running, then start the application:

```powershell
python app.py
```

Open <http://127.0.0.1:5000> in a browser.

### Restart after making code changes

If the application is running in the current terminal, press `Ctrl+C` and run:

```powershell
python app.py
```

If an older Flask process is still using port 5000, run the following commands
in PowerShell before starting the application again:

```powershell
Get-NetTCPConnection -LocalPort 5000 -State Listen -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty OwningProcess -Unique |
    ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }

python app.py
```

After restarting, refresh <http://127.0.0.1:5000>. Use `Ctrl+Shift+R` once if
the browser still displays an older page. Staging or committing changes is not
required for Flask to use the current working files.

## Usage

1. Upload one or more Markdown (`.md`) files or text-based PDF (`.pdf`) files.
2. Check the external sources you want the chatbot to search.
3. Enter a question in the chat box.

PDF files are converted to page-aware Markdown before chunking. Scanned or
image-only PDFs are not supported yet because this version does not perform OCR.
Each normal PDF page is stored as one chunk. A PDF page longer than 3,000
characters is split with a 300-character overlap. PDF-only searches retrieve up
to 10 page chunks; Markdown and mixed-source searches continue to retrieve 3.

Uploaded files are stored in `uploads/`, while embeddings and document chunks
are stored in `chroma_data/`. Both folders are local and excluded from Git.

## Optional terminal tools

The browser app is the main interface. These scripts are also available:

```powershell
python generate_embedding.py  # Add a Markdown source from the terminal
python phase1_chat.py          # Chat from the terminal
python retrieval_debug.py      # Inspect Chroma, BM25, and reranker results
```

The retrieval debugger asks you to select existing knowledge sources once, then
accepts repeated test queries. It logs the chunks returned by ChromaDB and BM25,
deduplicates them, displays the reranker's complete ordering, and shows the top
three relevant chunks that would be sent to Ollama. Low-scoring chunks are
removed, while the highest-ranked chunk is always retained. To preselect one
source, run:

```powershell
python retrieval_debug.py --source "Python_Concepts_and_Practice.pdf"
```

Application settings such as model names, upload size, and local ports are kept
in `config.py`. Browser chat history is invalidated whenever `app.py` is
restarted; uploaded knowledge sources remain stored locally in ChromaDB.
