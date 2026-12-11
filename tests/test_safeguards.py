import asyncio
import base64
import json as json_module
from decimal import Decimal

import httpx
import pymupdf
from fastapi.testclient import TestClient

from app import processor
from app.main import app
from app.schemas import Page

client = TestClient(app)


def document(*texts):
    with pymupdf.open() as doc:
        for text in texts:
            doc.new_page().insert_text((50, 50), text)
        return doc.tobytes()


def upload(*texts):
    return client.post("/invoices", files={"file": ("invoice.pdf", document(*texts))})


def result(*texts):
    task = upload(*texts).json()["task_id"]
    return client.get(f"/invoices/{task}").json()


def page(names, total):
    return Page(supplier="Shop", invoice_number="A1", date=None, currency="USD",
                subtotal=None, tax=None, shipping=None, discount=None, total=total,
                items=[dict(description=name, quantity=1, unit_price=10, amount=10)
                       for name in names])


def test_limit(monkeypatch):
    monkeypatch.setenv("MAX_PAGES", "1")
    assert upload("one", "two").status_code == 413


def test_timeout_preserves_finished_group(monkeypatch):
    monkeypatch.setenv("PAGES_PER_REQUEST", "1")
    monkeypatch.setenv("PROCESSING_TIMEOUT", "0.5")

    async def extract(client, data, mime, nums, context):
        if nums.start == 2:
            await asyncio.sleep(10)
        return {1: page(["Apple"], 10)}

    monkeypatch.setattr(processor, "extract", extract)
    job = result("Apple 1 10 10", "Orange 1 10 10")
    assert job["processed_pages"] == 1 and job["failed_pages"] == [2]
    assert job["quality"]["parts"]["coverage"] == 0.5
    assert job["status"] == "needs_review"
    assert "time limit" in job["issues"][0]


def test_fabrication_and_duplicate_with_balanced_total(monkeypatch):
    async def extract(*args):
        return {1: page(["Apple", "Apple", "Pear"], 30)}

    monkeypatch.setattr(processor, "extract", extract)
    job = result("Apple 1 10 10\nOrange 1 10 10\nLemon 1 10 10")
    assert job["quality"]["parts"]["totals"] == 1
    assert job["status"] == "needs_review"
    assert [i["suspect"] for i in job["result"]["items"]] == [False, True, True]
    assert any("2 possible unmatched" in s for s in job["issues"])


def test_overlap(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("GEMINI_RPM", "10000")
    monkeypatch.setenv("PAGES_PER_REQUEST", "5")
    sizes = []

    async def post(self, url, headers, json):
        parts = json["contents"][0]["parts"]
        with pymupdf.open(stream=base64.b64decode(parts[1]["inlineData"]["data"]),
                          filetype="pdf") as doc:
            sizes.append(len(doc))
        if len(parts) == 3:
            assert "context only" in parts[0]["text"]
            with pymupdf.open(stream=base64.b64decode(parts[2]["inlineData"]["data"]),
                              filetype="pdf") as ctx:
                assert len(ctx) == 1 and "Blue" in ctx[0].get_text()
            raw = page(["Blue Shirt"], 10).model_dump_json()
        else:
            raw = json_module.dumps({"pages": [
                dict(page([], None).model_dump(), page_number=i) for i in range(1, 6)]})
        candidate = {"finishReason": "STOP", "content": {"parts": [{"text": raw}]}}
        return httpx.Response(200, request=httpx.Request("POST", url), json={"candidates": [candidate]})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    job = result("A", "B", "C", "D", "Blue", "Shirt 1 10 10")
    assert sorted(sizes) == [1, 5]
    assert job["status"] == "completed", job["issues"]
    assert job["processed_pages"] == 6
    assert [(i["page"], i["source"]) for i in job["result"]["items"]] == [(6, "matched")]


def test_swapped_prices_and_real_duplicates(monkeypatch):
    async def extract(*args):
        output = page(["Apple", "Pear", "Pear"], 40)
        output.items[1].unit_price = output.items[1].amount = Decimal("20")
        return {1: output}

    monkeypatch.setattr(processor, "extract", extract)
    job = result("Apple 1 20 20\nPear 1 10 10\nPear 1 10 10")
    assert job["quality"]["parts"]["totals"] == 1
    assert [i["source"] for i in job["result"]["items"]] == ["mismatch", "mismatch", "matched"]
    job = result("Apple 1 10 10\nPear 1 20 20\nPear 1 10 10")
    assert job["status"] == "completed"


def test_unavailable_text_layer(monkeypatch):
    async def extract(*args):
        return {1: page(["Apple"], 10)}

    monkeypatch.setattr(processor, "extract", extract)
    job = result("")
    assert job["result"]["items"][0]["source"] == "unavailable"
    assert not job["result"]["items"][0]["suspect"]
