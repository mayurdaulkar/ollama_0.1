# Markdown and PDF Knowledge-Base Flow

This project uses one upload route and then selects a different chunking flow based on the file extension.

```mermaid
flowchart TD
    A[User uploads .md or .pdf] --> B[Flask saves file in uploads folder]
    B --> C{File type?}

    C -->|Markdown| D[Read Markdown text]
    D --> E[Split at Markdown headings]
    E --> F[Maximum 1,200 characters<br/>150-character overlap]

    C -->|PDF| G[Open text-based PDF<br/>No OCR]
    G --> H[Convert each PDF page to Markdown]
    H --> I[Process each page separately]
    I --> J[Keep page as one chunk if <= 3,000 characters<br/>Otherwise split with 300-character overlap]

    F --> K[Create embeddings with Ollama embedding model]
    J --> K
    K --> L[Add filename, type, chunk number<br/>and PDF page number]
    L --> M[Upsert chunks and vectors into ChromaDB]

    M --> N[User asks a question]
    N --> O[Embed the question and search ChromaDB]
    O --> P[Markdown or mixed sources: retrieve 3 chunks<br/>PDF-only sources: retrieve up to 6 chunks]
    P --> Q[Send retrieved context to the Ollama chat model]
```

## 1. Shared upload entry

- Flask receives and validates the file in [`upload_document()`](app.py#L73-L91).
- The file is saved in the `uploads` folder, then passed to `store_document_file()` at [`app.py:90-91`](app.py#L90-L91).
- `store_document_file()` chooses the Markdown or PDF path from the extension at [`generate_embedding.py:177-187`](generate_embedding.py#L177-L187).

## 2. Markdown flow

```text
Markdown file
  -> read text
  -> split at headings
  -> chunks of at most 1,200 characters
  -> 150-character overlap
  -> shared embedding and storage flow
```

- Markdown is read at [`generate_embedding.py:85-96`](generate_embedding.py#L85-L96).
- Heading-aware chunking happens in `split_markdown()` at [`generate_embedding.py:21-58`](generate_embedding.py#L21-L58).
- The current values are `CHUNK_SIZE = 1200` and `CHUNK_OVERLAP = 150` at [`config.py:12-13`](config.py#L12-L13).

## 3. PDF flow

```text
Text-based PDF
  -> find pages containing text
  -> convert each page to Markdown
  -> pass one page at a time to the PDF splitter
  -> keep page whole when <= 3,000 characters
  -> split longer pages with 300-character overlap
  -> shared embedding and storage flow
```

- PDF extraction and page-by-page Markdown conversion happen in `_read_pdf_chunks()` at [`generate_embedding.py:99-137`](generate_embedding.py#L99-L137).
- Page-specific splitting happens in `split_pdf_page()` at [`generate_embedding.py:61-82`](generate_embedding.py#L61-L82).
- The current values are `PDF_CHUNK_SIZE = 3000` and `PDF_CHUNK_OVERLAP = 300` at [`config.py:16-17`](config.py#L16-L17).
- Scanned/image-only PDFs are rejected because OCR is not currently used.

## 4. Shared embedding and ChromaDB storage

- Both paths send their prepared chunks to `_store_chunks()` at [`generate_embedding.py:140-168`](generate_embedding.py#L140-L168).
- `_store_chunks()` requests embeddings at [`generate_embedding.py:144`](generate_embedding.py#L144); the Ollama embedding request itself is in [`embeddings.py:9-20`](embeddings.py#L9-L20).
- The ChromaDB collection is opened at [`generate_embedding.py:145-146`](generate_embedding.py#L145-L146).
- Chunks, vectors, and metadata are saved with `collection.upsert()` at [`generate_embedding.py:163-168`](generate_embedding.py#L163-L168).
- PDF metadata also includes the original page number at [`generate_embedding.py:159-160`](generate_embedding.py#L159-L160).

## 5. Retrieval difference

- When only PDFs are selected, the application retrieves up to **6 chunks**. Markdown or mixed selections retrieve **3 chunks**. This decision is in [`phase1_chat.py:92-98`](phase1_chat.py#L92-L98).
- The question is embedded and used to query ChromaDB at [`phase1_chat.py:125-130`](phase1_chat.py#L125-L130).
