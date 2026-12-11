from .schemas import Invoice, Job, Quality
from .validator import Check

WEIGHTS = {"lines": 0.35, "totals": 0.30, "coverage": 0.25, "header": 0.10}
TOTALS = {"ok": 1.0, "unknown": 0.5, "mismatch": 0.0}


def assess(invoice: Invoice, found: Check, job: Job) -> Quality:
    """Grade the result from 0 to 100. Every part is a number from 0 to 1.

    lines     share of lines passing arithmetic and available source checks
    totals    1 if printed subtotal/total match our sums, 0.5 if nothing printed to compare, 0 if not
    coverage  share of pages that were actually read
    header    supplier and total present
    """
    items = len(invoice.items)
    parts = {
        "lines": 1 - len(found.bad_items) / items if items else 0.0,
        "totals": TOTALS[found.totals],
        "coverage": 1 - len(set(job.failed_pages)) / job.total_pages if job.total_pages else 0.0,
        "header": (bool((invoice.supplier or "").strip()) + (invoice.total is not None)) / 2,
    }
    score = round(100 * sum(WEIGHTS[name] * value for name, value in parts.items()))
    level = "high" if score >= 90 else "medium" if score >= 70 else "low"
    if level == "high" and (job.failed_pages or found.bad_items or job.issues):
        level = "medium"
    return Quality(score=score, level=level, parts={k: round(v, 2) for k, v in parts.items()})