import os
from io import BytesIO
from uuid import uuid4

import pymupdf
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, UploadFile
from PIL import Image

from .processor import process
from .schemas import Job

load_dotenv()
app = FastAPI(title="Invoice recognition")
jobs: dict[str, Job] = {}
LIMIT = 15 * 1024 * 1024


@app.post("/invoices", status_code=202)
async def upload(file: UploadFile, background_tasks: BackgroundTasks):
    data = await file.read(LIMIT + 1)
    if not data or len(data) > LIMIT:
        raise HTTPException(413 if data else 400, "Expected a non-empty file up to 15 MiB.")
    if data.startswith(b"%PDF-"):
        mime = "application/pdf"
        limit = int(os.getenv("MAX_PAGES", "100"))
        try:
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                if len(pdf) > limit:
                    raise HTTPException(413, f"Maximum allowed pages: {limit}.")
        except pymupdf.FileDataError:
            # Preserve the existing asynchronous failure response for unreadable PDFs.
            pass
    else:
        try:
            with Image.open(BytesIO(data), formats=["JPEG", "PNG"]) as image:
                mime = Image.MIME[image.format]
                image.verify()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise HTTPException(415, "Expected a PDF, JPEG or PNG.") from None

    job = Job(task_id=str(uuid4()))
    jobs[job.task_id] = job
    background_tasks.add_task(process, job, data, mime)
    return {"task_id": job.task_id, "status": job.status}


@app.get("/invoices/{task_id}")
async def status(task_id: str) -> Job:
    if task_id not in jobs:
        raise HTTPException(404, "Unknown task.")
    return jobs[task_id]
