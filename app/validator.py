from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP

from .schemas import Invoice

CENT = Decimal("0.01")


@dataclass
class Check:
    issues: list[str] = field(default_factory=list)
    bad_items: set[int] = field(default_factory=set)  # indexes (from 0) of lines that failed a check
    totals: str = "unknown"  # "ok" / "mismatch" / "unknown" (nothing printed to compare with)


def check(invoice: Invoice) -> Check:
    result = Check()
    issues = result.issues
    if not (invoice.supplier or "").strip():
        issues.append("Supplier missing.")
    if not invoice.items:
        issues.append("No line items found.")
    if invoice.total is None:
        issues.append("Invoice total missing.")

    for index, item in enumerate(invoice.items):
        label = f"Page {item.page}, item {index + 1}"

        def bad(message: str):
            issues.append(f"{label}: {message}")
            result.bad_items.add(index)

        if not item.description or None in (item.quantity, item.unit_price, item.amount):
            bad("incomplete line.")
            continue
        gross = item.quantity * item.unit_price
        rate, deduction = item.discount_percent, item.discount_amount
        if rate is not None:
            if not 0 <= rate <= 100:
                bad("invalid discount percentage.")
                continue
            computed = gross * rate / 100
            if deduction is None:
                deduction = computed
            elif abs(deduction - computed) > CENT:
                bad("discount amount differs from rate.")
        if deduction is not None and (deduction < 0 or deduction > abs(gross)):
            bad("invalid discount amount.")
            continue
        net = (gross - (deduction or 0)).quantize(CENT, rounding=ROUND_HALF_UP)
        if abs(net - item.amount) > CENT:
            bad(f"expected {net} after line discount, found {item.amount}.")

    if not invoice.items or any(row.amount is None for row in invoice.items):
        issues.append("Cannot verify totals without all line amounts.")
        return result

    subtotal = sum(row.amount for row in invoice.items)
    if invoice.subtotal is not None:
        if abs(subtotal - invoice.subtotal) > CENT:
            issues.append(f"Items sum to {subtotal}, printed subtotal is {invoice.subtotal}.")
            result.totals = "mismatch"
        else:
            result.totals = "ok"
    expected = subtotal + (invoice.tax or 0) + (invoice.shipping or 0) - (invoice.discount or 0)
    if invoice.total is not None:
        if abs(expected - invoice.total) > CENT:
            issues.append(f"Calculated total {expected}, printed total {invoice.total}. "
                          f"Difference: {invoice.total - expected}. Check taxes and discounts.")
            result.totals = "mismatch"
        elif result.totals != "mismatch":
            result.totals = "ok"
    return result


def validate(invoice: Invoice) -> list[str]:
    return check(invoice).issues