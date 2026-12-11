from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Item(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    amount: Decimal | None
    discount_percent: Decimal | None = None
    discount_amount: Decimal | None = None


class Line(Item):
    page: int
    source: Literal["matched", "mismatch", "unavailable"] = "unavailable"
    suspect: bool = False  # failed a check, show it to the user


class Page(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    supplier: str | None
    invoice_number: str | None
    date: str | None
    currency: str | None
    items: list[Item]
    subtotal: Decimal | None
    tax: Decimal | None
    shipping: Decimal | None
    discount: Decimal | None
    total: Decimal | None


class NumberedPage(Page):
    page_number: int


class Chunk(BaseModel):
    pages: list[NumberedPage]


class Invoice(Page):
    items: list[Line]


class Quality(BaseModel):
    score: int  # 0-100
    level: Literal["high", "medium", "low"]
    parts: dict[str, float]  # lines, totals, coverage, header: each from 0 to 1


class Job(BaseModel):
    task_id: str
    status: Literal["processing", "completed", "needs_review", "failed"] = "processing"
    total_pages: int = 0
    processed_pages: int = 0
    failed_pages: list[int] = []
    quality: Quality | None = None
    result: Invoice | None = None
    issues: list[str] = []