"""Flask web interface for Ollama RAG Chat."""

import secrets
import threading
import uuid
from pathlib import Path

import chromadb
from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename

from bm25_index import delete_source_chunks
from config import (
    CHROMA_PATH,
    COLLECTION_NAME,
    MAX_UPLOAD_SIZE,
    UPLOAD_FOLDER,
    WEB_DEBUG,
    WEB_HOST,
    WEB_PORT,
)
from generate_embedding import calculate_file_hash, store_document_file
from phase1_chat import answer_question


app = Flask(__name__)
# A new key on every app start makes old browser chat sessions unreadable.
app.config["SECRET_KEY"] = secrets.token_hex(32)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_SIZE

upload_jobs = {}
upload_jobs_lock = threading.Lock()


def knowledge_base_status():
    """Return the external files currently stored in the knowledge base."""
    try:
        client = chromadb.PersistentClient(path=CHROMA_PATH)
        collection = client.get_collection(name=COLLECTION_NAME)
        records = collection.get(include=["metadatas"])
        source_files = sorted(
            {
                metadata["source_file"]
                for metadata in records["metadatas"]
                if metadata and "source_file" in metadata
            }
        )
        return source_files
    except Exception:
        return []


def _select_source(source_file):
    """Add one source to an explicit browser selection."""
    selected_sources = session.get("selected_sources")
    if selected_sources is None:
        return
    if source_file not in selected_sources:
        session["selected_sources"] = selected_sources + [source_file]


def _find_duplicate_source(content_hash):
    """Return the stored source with the same content, including legacy uploads."""
    source_files = knowledge_base_status()
    try:
        collection = chromadb.PersistentClient(path=CHROMA_PATH).get_collection(
            name=COLLECTION_NAME
        )
        records = collection.get(include=["metadatas"])
        for metadata in records["metadatas"]:
            if metadata and metadata.get("content_hash") == content_hash:
                return metadata.get("source_file")
    except Exception:
        pass

    # Older records do not have content_hash metadata, so compare their saved files.
    for source_file in source_files:
        saved_file = Path(UPLOAD_FOLDER) / source_file
        if saved_file.is_file() and calculate_file_hash(saved_file) == content_hash:
            return source_file
    return None


def _set_upload_job(job_id, **changes):
    with upload_jobs_lock:
        upload_jobs[job_id].update(changes)


def _run_upload_job(job_id, pending_path, final_path, source_file, content_hash):
    """Process an upload in the background while preserving the existing source."""
    try:
        result = store_document_file(
            pending_path,
            content_hash=content_hash,
            source_name=source_file,
            progress_callback=lambda value: _set_upload_job(
                job_id, progress=value
            ),
        )
        pending_path.replace(final_path)
        _set_upload_job(
            job_id,
            status="completed",
            progress=100,
            source_file=result["source_file"],
        )
    except Exception as error:
        pending_path.unlink(missing_ok=True)
        _set_upload_job(
            job_id,
            status="error",
            error=str(error),
            message=str(error),
        )


def home():
    """Render the main page with its current knowledge-base status."""
    source_files = knowledge_base_status()
    selected_sources = session.get("selected_sources")
    if selected_sources is None:
        selected_sources = source_files
    else:
        selected_sources = [
            source_file for source_file in selected_sources if source_file in source_files
        ]

    return render_template(
        "index.html",
        chat_history=session.get("chat_history", []),
        ready=bool(source_files),
        source_files=source_files,
        selected_sources=selected_sources,
    )


@app.get("/")
def index():
    return home()


@app.post("/upload")
def upload_document():
    uploaded_file = request.files.get("knowledge_file")
    if uploaded_file is None or not uploaded_file.filename:
        return jsonify(
            status="error",
            message="Choose a Markdown (.md) or PDF (.pdf) file first.",
        ), 400

    filename = secure_filename(uploaded_file.filename)
    if not filename or Path(filename).suffix.lower() not in {".md", ".pdf"}:
        return jsonify(
            status="error",
            message="Only Markdown (.md) and PDF (.pdf) files can be uploaded.",
        ), 400

    upload_path = Path(UPLOAD_FOLDER)
    upload_path.mkdir(exist_ok=True)
    file_path = upload_path / filename
    pending_path = upload_path / f".pending-{uuid.uuid4().hex}{Path(filename).suffix}"

    try:
        uploaded_file.save(pending_path)
        content_hash = calculate_file_hash(pending_path)
    except Exception as error:
        pending_path.unlink(missing_ok=True)
        return jsonify(status="error", message=str(error)), 400

    duplicate_source = _find_duplicate_source(content_hash)
    if duplicate_source:
        pending_path.unlink(missing_ok=True)
        _select_source(duplicate_source)
        message = (
            f"File already exists: {duplicate_source}. "
            "It has been selected as an active knowledge source."
        )
        flash(message, "success")
        return jsonify(
            status="duplicate",
            progress=100,
            source_file=duplicate_source,
            message=message,
        )

    replace_existing = request.form.get("replace") == "true"
    if filename in knowledge_base_status() and not replace_existing:
        pending_path.unlink(missing_ok=True)
        return jsonify(
            status="conflict",
            message=(
                f"{filename} already exists, but its content is different. "
                "Do you want to replace it?"
            ),
        ), 409

    job_id = uuid.uuid4().hex
    with upload_jobs_lock:
        upload_jobs[job_id] = {
            "status": "processing",
            "progress": 20,
            "source_file": filename,
            "announced": False,
        }

    worker = threading.Thread(
        target=_run_upload_job,
        args=(job_id, pending_path, file_path, filename, content_hash),
        daemon=True,
    )
    worker.start()
    return jsonify(status="processing", progress=20, job_id=job_id), 202


@app.get("/upload/status/<job_id>")
def upload_status(job_id):
    with upload_jobs_lock:
        job = upload_jobs.get(job_id)
        if job is None:
            return jsonify(status="error", message="Upload job was not found."), 404
        result = dict(job)
        if job["status"] in {"completed", "error"} and not job["announced"]:
            job["announced"] = True
            should_announce = True
        else:
            should_announce = False

    if should_announce and result["status"] == "completed":
        _select_source(result["source_file"])
        flash(
            f"{result['source_file']} has been uploaded and selected.",
            "success",
        )
    elif should_announce and result["status"] == "error":
        flash(f"Embedding failed: {result['message']}", "error")

    return jsonify(result)


@app.post("/sources/delete")
def delete_source():
    """Remove one uploaded source from both indexes and local storage."""
    source_file = request.form.get("source_file", "").strip()
    if not source_file or secure_filename(source_file) != source_file:
        flash("Invalid knowledge source.", "error")
        return redirect(url_for("index"))
    if source_file not in knowledge_base_status():
        flash(f"Knowledge source not found: {source_file}", "error")
        return redirect(url_for("index"))

    try:
        collection = chromadb.PersistentClient(path=CHROMA_PATH).get_collection(
            name=COLLECTION_NAME
        )
        records = collection.get(where={"source_file": source_file}, include=[])
        if records["ids"]:
            collection.delete(ids=records["ids"])
        delete_source_chunks(source_file)
        (Path(UPLOAD_FOLDER) / source_file).unlink(missing_ok=True)
    except Exception as error:
        flash(f"Could not delete {source_file}: {error}", "error")
        return redirect(url_for("index"))

    selected_sources = session.get("selected_sources")
    if selected_sources is not None:
        session["selected_sources"] = [
            selected for selected in selected_sources if selected != source_file
        ]
    flash(f"{source_file} was deleted from the knowledge base.", "success")
    return redirect(url_for("index"))


@app.post("/ask")
def ask():
    question = request.form.get("question", "").strip()
    selected_sources = request.form.getlist("selected_sources")
    if not question:
        flash("Enter a question first.", "error")
        return redirect(url_for("index"))
    if not selected_sources:
        flash("Select at least one external data source first.", "error")
        return redirect(url_for("index"))

    try:
        history = session.get("chat_history", [])
        answer = answer_question(
            question,
            messages=history,
            selected_sources=selected_sources,
        )
    except Exception as error:
        flash(f"Could not answer the question: {error}", "error")
        return redirect(url_for("index"))

    # Keep a small recent history for the browser session and for follow-up questions.
    session["chat_history"] = (
        history
        + [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
    )[-12:]
    session["selected_sources"] = selected_sources
    return redirect(url_for("index"))


@app.post("/clear-chat")
def clear_chat():
    session.pop("chat_history", None)
    return redirect(url_for("index"))


@app.errorhandler(RequestEntityTooLarge)
def handle_large_upload(_error):
    if request.path == url_for("upload_document"):
        return jsonify(
            status="error",
            message="The uploaded file is larger than 5 MB.",
        ), 413
    flash("The uploaded file is larger than 5 MB.", "error")
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(host=WEB_HOST, port=WEB_PORT, debug=WEB_DEBUG)
