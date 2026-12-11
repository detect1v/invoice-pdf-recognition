from decimal import Decimal, ROUND_HALF_UP

from .schemas import Invoice

CENT = Decimal("0.01")


def validate(invoice: Invoice) -> list[str]:
    issues = []
    if not (invoice.supplier or "").strip():
        issues.append("Supplier missing.")
    if not invoice.items:
        issues.append("No line items found.")
    if invoice.total is None:
        issues.append("Invoice total missing.")

    for i, item in enumerate(invoice.items, 1):
        label = f"Page {item.page}, item {i}"
        if not item.description or None in (item.quantity, item.unit_price, item.amount):
            issues.append(f"{label}: incomplete line.")
            continue
        gross = item.quantity * item.unit_price
        rate, deduction = item.discount_percent, item.discount_amount
        if rate is not None:
            if not 0 <= rate <= 100:
                issues.append(f"{label}: invalid discount percentage.")
                continue
            computed = gross * rate / 100
            if deduction is None:
                deduction = computed
            elif abs(deduction - computed) > CENT:
                issues.append(f"{label}: discount amount differs from rate.")
        if deduction is not None and (deduction < 0 or deduction > abs(gross)):
            issues.append(f"{label}: invalid discount amount.")
            continue
        net = (gross - (deduction or 0)).quantize(CENT, rounding=ROUND_HALF_UP)
        if abs(net - item.amount) > CENT:
            issues.append(f"{label}: expected {net} after line discount, found {item.amount}.")

    if not invoice.items or any(row.amount is None for row in invoice.items):
        issues.append("Cannot verify totals without all line amounts.")
        return issues

    subtotal = sum(row.amount for row in invoice.items)
    if invoice.subtotal is not None and abs(subtotal - invoice.subtotal) > CENT:
        issues.append(f"Items sum to {subtotal}, printed subtotal is {invoice.subtotal}.")
    expected = subtotal + (invoice.tax or 0) + (invoice.shipping or 0) - (invoice.discount or 0)
    if invoice.total is not None and abs(expected - invoice.total) > CENT:
        issues.append(f"Calculated total {expected}, printed total {invoice.total}. "
                      f"Difference: {invoice.total - expected}. Check taxes and discounts.")
    return issues
