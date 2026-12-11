import base64
import json
from io import BytesIO

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app

client = TestClient(app)


def pdf(count):
    with pymupdf.open() as doc:
        for n in range(1, count + 1):
            doc.new_page().insert_text((50, 50), str(n))
        return doc.tobytes()


def submit(data):
    response = client.post("/invoices", files={"file": ("invoice", data)})
    assert response.status_code == 202
    assert response.json()["status"] == "processing"
    return client.get("/invoices/" + response.json()["task_id"]).json()


@pytest.fixture
def gemini(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("GEMINI_RPM", "10000")
    monkeypatch.setenv("PAGES_PER_REQUEST", "1")
    calls = []
    options = {"count": 1}

    async def post(self, url, headers, json):
        part = json["contents"][0]["parts"][1]["inlineData"]
        n = 1
        if part["mimeType"] == "application/pdf":
            with pymupdf.open(stream=base64.b64decode(part["data"]), filetype="pdf") as page:
                assert len(page) == 1
                n = int(page[0].get_text())
        calls.append(n)
        request = httpx.Request("POST", url)
        if n == options.get("fail") or (n == options.get("retry") and calls.count(n) == 1):
            return httpx.Response(503, request=request)
        text = page_json(n, options)
        candidate = {"finishReason": "STOP", "content": {"parts": [{"text": text}]}}
        return httpx.Response(200, request=request, json={"candidates": [candidate]})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return calls, options


def page_json(n, options):
    return json.dumps(dict(supplier="Shop" if n == 1 else None, invoice_number="123",
                           date=None, currency="USD", subtotal=None, tax=None, shipping=None,
                           discount=None, total=options.get("total", n) if n == options["count"] else None,
                           items=[dict(description="Apple", quantity=1, unit_price=1, amount=1)]))


def test_large_pdf(gemini):
    calls, options = gemini
    options.update(count=50, retry=7)
    job = submit(pdf(50))
    assert job["status"] == "completed", job["issues"]
    assert len(calls) == 51 and calls.count(7) == 2
    assert [row["page"] for row in job["result"]["items"]] == list(range(1, 51))


def test_partial(gemini):
    calls, options = gemini
    options.update(count=3, fail=2)
    job = submit(pdf(3))
    assert job["status"] == "needs_review"
    assert job["failed_pages"] == [2]
    assert len(job["result"]["items"]) == 2


def test_provider_down(gemini):
    calls, options = gemini
    options.update(fail=1)
    assert submit(pdf(1))["status"] == "failed"
    assert calls == [1, 1]


@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
def test_mismatch_without_retry(gemini, fmt):
    calls, options = gemini
    options.update(total=9)
    image = BytesIO()
    Image.new("RGB", (10, 10)).save(image, fmt)
    job = submit(image.getvalue())
    assert job["status"] == "needs_review"
    assert "Difference" in job["issues"][0]
    assert calls == [1]


def test_invalid():
    assert client.post("/invoices", files={"file": ("fake.pdf", b"bad")}).status_code == 415
    assert client.get("/invoices/unknown").status_code == 404
    assert submit(b"%PDF-broken")["status"] == "failed"


@pytest.mark.parametrize("size", [1, 5])
def test_complex(gemini, monkeypatch, size):
    expected = []
    with pymupdf.open() as doc:
        for n in range(1, 51):
            page = doc.new_page()
            page.insert_text((50, 50), f"Page {n}")
            for i in range(10):
                name = f"SKU-{n:02}-{i}"
                expected.append((n, name))
                page.insert_text((50, 80 + 20 * i), f"{name} 2.50 10.00 20 20.00")
        page.insert_text((50, 320), "Subtotal 10000 Discount 300 Tax 1940 Total 11640")
        document = doc.tobytes()
    monkeypatch.setenv("PAGES_PER_REQUEST", str(size))
    calls = []

    async def reply(self, url, headers, **kwargs):
        body = kwargs["json"]
        data = base64.b64decode(body["contents"][0]["parts"][1]["inlineData"]["data"])
        pages = []
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            calls.append(len(doc))
            for page in doc:
                text = page.get_text()
                n = int(text.split("Page ")[1].split()[0])
                fields = json.loads(page_json(n, {"count": 50}))
                fields.update(page_number=n, total=None, items=[])
                for line in text.splitlines()[1:11]:
                    name, qty, price, pct, amount = line.split()
                    fields["items"].append(dict(description=name, quantity=qty, unit_price=price,
                                                discount_percent=pct, amount=amount))
                if n == 50:
                    fields.update(subtotal=10000, discount=300, tax=1940, total=11640)
                pages.append(fields)
        raw = json.dumps({"pages": pages} if len(pages) > 1 else pages[0])
        candidate = {"finishReason": "STOP", "content": {"parts": [{"text": raw}]}}
        return httpx.Response(200, request=httpx.Request("POST", url), json={"candidates":[candidate]})

    monkeypatch.setattr(httpx.AsyncClient, "post", reply)
    job = submit(document)
    assert calls == [size] * (50 // size)
    assert job["status"] == "completed", job["issues"]
    assert [(i["page"], i["description"]) for i in job["result"]["items"]] == expected


def test_discount():
    from app.schemas import Invoice
    from app.validator import validate
    data = json.loads(page_json(1, {"count": 1, "total": 80}))
    data["items"][0].update(unit_price=100, amount=80, page=1, discount_amount=20)
    assert not validate(Invoice(**data))
    data["items"][0].update(discount_percent=20)
    assert not validate(Invoice(**data))
    data["items"][0].update(discount_percent=10)
    assert validate(Invoice(**data))
    data["items"][0].update(discount_percent=20, amount=85)
    assert any("expected 80" in i for i in validate(Invoice(**data)))


def test_wrong_page_numbers(gemini, monkeypatch):
    monkeypatch.setenv("PAGES_PER_REQUEST", "5")
    async def post(self, url, **kwargs):
        page = dict(json.loads(page_json(1, {"count": 2})), page_number=1)
        raw = json.dumps({"pages": [page, page]})
        candidate = {"finishReason": "STOP", "content": {"parts": [{"text": raw}]}}
        return httpx.Response(200, request=httpx.Request("POST", url), json={"candidates":[candidate]})
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert submit(pdf(2))["failed_pages"] == [1, 2]


def test_rate_limit(monkeypatch):
    import asyncio
    from collections import deque
    from types import SimpleNamespace
    from app import ai

    clock = [0.0]

    async def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setenv("GEMINI_RPM", "5")
    monkeypatch.setattr(ai, "starts", deque())
    monkeypatch.setattr(ai, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(ai, "asyncio", SimpleNamespace(sleep=sleep))

    async def run():
        for _ in range(5):
            await ai.wait_for_slot()
        assert clock[0] == 0
        await ai.wait_for_slot()
        assert clock[0] == 60

    asyncio.run(run())




def test_quality_complete(gemini):
    calls, options = gemini
    options.update(count=3)
    job = submit(pdf(3))
    assert job["status"] == "completed", job["issues"]
    assert job["quality"] == {"score": 100, "level": "high",
                              "parts": {"lines": 1.0, "totals": 1.0, "coverage": 1.0, "header": 1.0}}
    assert not any(row["suspect"] for row in job["result"]["items"])


def test_quality_drops_when_page_is_lost(gemini):
    calls, options = gemini
    options.update(count=3, fail=2)
    job = submit(pdf(3))
    assert job["status"] == "needs_review"
    quality = job["quality"]
    assert quality["parts"]["coverage"] == 0.67
    assert quality["parts"]["totals"] == 0
    assert quality["level"] == "low"


def test_quality_missing_for_failed_job(gemini):
    calls, options = gemini
    options.update(fail=1)
    assert submit(pdf(1))["quality"] is None


def test_bad_line_is_marked_suspect():
    from app.schemas import Invoice
    from app.validator import check
    data = json.loads(page_json(1, {"count": 1, "total": 2}))
    good = dict(data["items"][0], page=1)
    wrong = dict(good, amount=5)
    data["items"] = [good, wrong]
    found = check(Invoice(**data))
    assert found.bad_items == {1}
    assert found.totals == "mismatch"


def test_assess_without_printed_totals_is_only_medium():
    from app.quality import assess
    from app.schemas import Invoice, Job
    from app.validator import check
    data = json.loads(page_json(1, {"count": 2}))
    data["items"][0]["page"] = 1
    invoice = Invoice(**data)
    found = check(invoice)
    assert found.totals == "unknown"
    quality = assess(invoice, found, Job(task_id="x", total_pages=1))
    assert (quality.score, quality.level) == (80, "medium")
