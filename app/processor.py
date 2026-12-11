import asyncio
import logging
import os
from itertools import batched
from collections.abc import Iterator

import httpx
import pymupdf

from .ai import DailyLimit, PageError, ProviderError, extract
from .schemas import Invoice, Job, Line, Page
from .quality import assess
from .validator import check
from .source_validator import verify_source


def fragment(pdf, first, last):
    with pymupdf.open() as part:
        part.insert_pdf(pdf, from_page=first, to_page=last)
        return part.tobytes()


def split(data: bytes, mime: str, job: Job, source: dict) -> Iterator[tuple[range, bytes, bytes | None]]:
    if mime != "application/pdf":
        job.total_pages = 1
        yield range(1, 2), data, None
        return
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        if pdf.needs_pass:
            raise ValueError("Password-protected PDF.")
        job.total_pages = len(pdf)
        size = int(os.getenv("PAGES_PER_REQUEST", "5"))
        if not 1 <= size <= 5:
            raise ProviderError("PAGES_PER_REQUEST must be between 1 and 5.")
        for index in range(0, len(pdf), size):
            end = min(index + size, len(pdf))
            for i in range(index, end):
                source[i + 1] = pdf[i].get_text("words")
            context = fragment(pdf, index - 1, index - 1) if index else None
            yield range(index + 1, end + 1), fragment(pdf, index, end - 1), context


def merge(pages: dict[int, Page], issues: list[str]) -> Invoice:
    fields = {}
    for name in Page.model_fields.keys() - {"items"}:
        values = [getattr(p, name) for p in pages.values() if getattr(p, name) is not None]
        if len(set(values)) > 1:
            issues.append(f"Conflicting values for {name} across pages.")
        fields[name] = values[0] if values else None
    lines = [Line(**row.model_dump(), page=n)
             for n, page in sorted(pages.items()) for row in page.items]
    return Invoice(**fields, items=lines)


async def process(job: Job, data: bytes, mime: str):
    pages = {}
    source = {}
    exhausted = False
    timeout = float(os.getenv("PROCESSING_TIMEOUT", "900"))

    async def read_group(nums, content, context):
        nonlocal exhausted
        try:
            pages.update(await extract(client, content, mime, nums, context))
        except DailyLimit:
            exhausted = True
        except PageError as exc:
            job.issues.append(f"Pages {nums.start}-{nums.stop - 1}: {exc}")
        job.processed_pages += len(nums)

    try:
        try:
            async with asyncio.timeout(timeout), httpx.AsyncClient(timeout=60) as client:
                for batch in batched(split(data, mime, job, source), 5):
                    results = await asyncio.gather(
                        *(read_group(*group) for group in batch), return_exceptions=True
                    )
                    for error in results:
                        if isinstance(error, Exception):
                            raise error
                    if exhausted:
                        job.issues.append("Gemini daily quota exhausted (HTTP 429). Remaining pages skipped.")
                        break
        except TimeoutError:
            job.issues.append(f"Processing time limit exceeded ({timeout:g} seconds).")
        except ProviderError as exc:
            job.issues.append(str(exc))

        job.failed_pages = sorted(set(range(1, job.total_pages + 1)) - pages.keys())
        if pages:
            invoice = merge(pages, job.issues)
            found = check(invoice)
            verify_source(invoice, source, pages, found)
            job.issues.extend(found.issues)
            for index in found.bad_items:
                invoice.items[index].suspect = True
            if invoice.items or invoice.supplier or invoice.total is not None:
                job.result = invoice
                job.quality = assess(invoice, found, job)
                job.status = "needs_review" if job.issues else "completed"
                return
        job.issues.append("No usable invoice data.")
    except (pymupdf.FileDataError, ValueError):
        job.issues.append("Cannot read document. Check for damage or password protection.")
    except Exception:
        logging.exception("Processing failed for %s", job.task_id)
        job.issues.append("Unexpected processing error.")
    job.status = "failed"