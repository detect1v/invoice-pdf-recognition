import asyncio
import logging
import os
from itertools import batched
from collections.abc import Iterator

import httpx
import pymupdf

from .ai import DailyLimit, PageError, ProviderError, extract
from .schemas import Invoice, Job, Line, Page
from .validator import validate


def split(data: bytes, mime: str, job: Job) -> Iterator[tuple[range, bytes]]:
    if mime != "application/pdf":
        job.total_pages = 1
        yield range(1, 2), data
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
            with pymupdf.open() as page:
                page.insert_pdf(pdf, from_page=index, to_page=end - 1)
                yield range(index + 1, end + 1), page.tobytes()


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
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            for batch in batched(split(data, mime, job), 5):
                results = await asyncio.gather(
                    *(extract(client, content, mime, nums) for nums, content in batch),
                    return_exceptions=True,
                )
                exhausted = False
                for (nums, _), result in zip(batch, results):
                    job.processed_pages += len(nums)
                    if isinstance(result, DailyLimit):
                        exhausted = True
                    elif isinstance(result, PageError):
                        job.failed_pages.extend(nums)
                        job.issues.append(f"Pages {nums.start}-{nums.stop - 1}: {result}")
                    elif isinstance(result, Exception):
                        raise result
                    else:
                        pages.update(result)
                if exhausted:
                    job.failed_pages = sorted(set(range(1, job.total_pages + 1)) - pages.keys())
                    job.issues.append("Gemini daily quota exhausted (HTTP 429). Remaining pages skipped.")
                    break

        if pages:
            invoice = merge(pages, job.issues)
            job.issues.extend(validate(invoice))
            if invoice.items or invoice.supplier or invoice.total is not None:
                job.result = invoice
                job.status = "needs_review" if job.issues else "completed"
                return
        job.issues.append("No usable invoice data.")
    except ProviderError as exc:
        job.issues.append(str(exc))
    except (pymupdf.FileDataError, ValueError):
        job.issues.append("Cannot read document. Check for damage or password protection.")
    except Exception:
        logging.exception("Processing failed for %s", job.task_id)
        job.issues.append("Unexpected processing error.")
    job.status = "failed"
