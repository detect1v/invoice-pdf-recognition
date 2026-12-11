"""Conservative checks for text PDFs with one printed row per line."""
import re
from decimal import Decimal, InvalidOperation

from .schemas import Invoice, Page
from .validator import Check


def number(word):
    value = word.strip("$€£₴%").replace("\u2212", "-")
    if not re.fullmatch(r"[+-]?\d+(?:[.,]\d+)*", value):
        return None
    if "," in value and "." in value:
        grouping = "," if value.rfind(".") > value.rfind(",") else "."
        value = value.replace(grouping, "")
    try:
        return Decimal(value.replace(",", "."))
    except InvalidOperation:
        return None


def tokens(text):
    return set(re.findall(r"\w+", text.casefold()))


def rows(words):
    # Separate PDF text blocks can still belong to the same visual line.
    lines = []
    top = None
    for x, y, _, _, word, *_ in sorted(words, key=lambda w: w[1]):
        if top is None or y - top > 3:
            lines.append([])
            top = y
        lines[-1].append((x, word))
    return [[word for _, word in sorted(line)] for line in lines]


def candidates(lines, previous):
    result = []
    for i, line in enumerate(lines):
        values = [n for word in line if (n := number(word)) is not None]
        if not values:
            continue
        text = " ".join(line)
        if re.match(r"^(?:sub\s*total|total|tax|vat|discount|shipping|page|balance)\b", text, re.I):
            continue
        if not any(c.isalpha() for c in text) and len(values) < 3:
            continue
        # A continuation may have only numbers or a short suffix on this page.
        names = tokens(" ".join(w for w in line if number(w) is None))
        if i and not any(number(w) is not None for w in lines[i - 1]):
            names |= tokens(" ".join(lines[i - 1]))
        if not result and previous and len(values) >= 3:
            names |= tokens(previous)
        result.append((names, values))
    return result


def matches(item, names, values):
    description = tokens(item.description or "")
    if not description or not description.issubset(names) or item.amount != values[-1]:
        return False
    if len(values) >= 3 and item.quantity is not None and item.unit_price is not None:
        return any(pair == (item.quantity, item.unit_price)
                   for pair in zip(values[:-2], values[1:-1]))
    return True


def verify_source(invoice: Invoice, source: dict, pages: dict[int, Page], found: Check):
    offset = 0
    for n in sorted(pages):
        lines = rows(source.get(n, []))
        prior = rows(source.get(n - 1, []))
        tail = ""
        if prior and not any(number(w) is not None for w in prior[-1]):
            tail = " ".join(prior[-1])
        available = candidates(lines, tail)
        count = len(pages[n].items)
        if available:
            for index in range(offset, offset + count):
                item = invoice.items[index]
                for k, (names, values) in enumerate(available):
                    if matches(item, names, values):
                        item.source = "matched"
                        available.pop(k)
                        break
                else:
                    item.source = "mismatch"
                    found.bad_items.add(index)
                    found.issues.append(f"Page {n}, item {index + 1}: no matching PDF row.")
            unused = sum(len(values) >= 3 for _, values in available)
            if unused:
                found.issues.append(f"Page {n}: {unused} possible unmatched PDF rows.")
        offset += count
