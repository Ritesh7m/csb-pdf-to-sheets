from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from pathlib import Path
from threading import Lock, Thread
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.extractor import HEADERS, ExtractionError, extract_pdf
from app.google_client import (DEFAULT_FOLDER, MAX_PDF_BYTES, SHEET_GID, SPREADSHEET_ID,
                               GoogleClient, GoogleError, credentials_configured, folder_id)

app = FastAPI(title="CSB PDF Importer")
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")
jobs: OrderedDict[str, dict] = OrderedDict()
state_lock = Lock()
import_lock = Lock()


@app.middleware("http")
async def local_requests(request: Request, call_next):
    # The default server is local. Reject cross-origin mutations from other websites.
    if request.method in {"POST", "PUT", "DELETE", "PATCH"}:
        origin = request.headers.get("origin")
        expected = f"{request.url.scheme}://{request.headers.get('host')}"
        if (origin and origin != expected) or request.headers.get("sec-fetch-site") == "cross-site":
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "Cross-origin requests are not allowed."}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    return response


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/config")
def config():
    return {"folder_id": DEFAULT_FOLDER, "spreadsheet_id": SPREADSHEET_ID, "gid": SHEET_GID,
            "google_configured": credentials_configured(), "headers": HEADERS}


@app.post("/api/preview")
async def preview(file: UploadFile = File(...)):
    data = await file.read(MAX_PDF_BYTES + 1)
    await file.close()
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(413, "PDF exceeds the 30 MB limit.")
    # Use a worker so PDF processing does not block polling requests.
    from starlette.concurrency import run_in_threadpool
    try:
        shipment = await run_in_threadpool(extract_pdf, data)
    except ExtractionError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"headers": HEADERS, "values": shipment.values}


class ImportRequest(BaseModel):
    folder: str = Field(min_length=10, max_length=500)
    recursive: bool = False


def update(job_id: str, **fields):
    with state_lock:
        jobs[job_id].update(fields)


def add_result(job_id: str, item: dict):
    with state_lock:
        jobs[job_id]["results"].append(item)
        jobs[job_id][item["status"]] += 1
        jobs[job_id]["processed"] += 1


def run_import(job_id: str, root: str, recursive: bool):
    client = None
    try:
        client = GoogleClient()
        update(job_id, message="Reading Drive folder…")
        files = client.list_pdfs(root, recursive)
        update(job_id, total=len(files))
        if not files:
            update(job_id, status="complete", message="No PDF files were found in this folder.")
            return
        client.prepare_sheet()
        for file in files:
            update(job_id, message=f"Processing {file['name']}")
            try:
                shipment = extract_pdf(client.download(file))
            except (ExtractionError, GoogleError) as exc:
                add_result(job_id, {"name": file["name"], "status": "failed", "message": str(exc)})
                continue
            try:
                appended = client.append(shipment)
            except GoogleError as exc:
                # A lost response could mean the write succeeded. Do not retry it automatically.
                add_result(job_id, {"name": file["name"], "status": "failed", "message": str(exc)})
                raise
            add_result(job_id, {"name": file["name"], "status": "appended" if appended else "skipped",
                                "message": "Appended to sheet" if appended else "Already in sheet (same AWB and CSB number)",
                                "values": shipment.values})
        update(job_id, status="complete", message="Import finished. Review any failed files below.")
    except GoogleError as exc:
        update(job_id, status="error", message=str(exc))
    except Exception:
        import logging
        logging.exception("Import job failed")
        update(job_id, status="error", message="Unexpected import error. Check the server log and sheet before retrying.")
    finally:
        if client:
            client.close()
        import_lock.release()


@app.post("/api/imports", status_code=202)
def start_import(body: ImportRequest):
    try:
        root = folder_id(body.folder)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not credentials_configured():
        raise HTTPException(503, "Google is not connected. Fill the Google credentials in .env; see README.md.")
    if not import_lock.acquire(blocking=False):
        raise HTTPException(409, "An import is already running. Wait for it to finish.")
    job_id = uuid4().hex
    with state_lock:
        while len(jobs) >= 20:
            jobs.popitem(last=False)
        jobs[job_id] = {"id": job_id, "status": "running", "message": "Starting import…", "total": 0,
                        "processed": 0, "appended": 0, "skipped": 0, "failed": 0, "results": []}
    try:
        Thread(target=run_import, args=(job_id, root, body.recursive), daemon=True).start()
    except Exception:
        import_lock.release()
        raise
    return {"job_id": job_id}


@app.get("/api/imports/{job_id}")
def import_status(job_id: str):
    with state_lock:
        if job_id not in jobs:
            raise HTTPException(404, "Import not found. Job history clears when the server restarts.")
        return deepcopy(jobs[job_id])
