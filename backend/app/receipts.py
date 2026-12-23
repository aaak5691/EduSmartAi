"""Draws a receipt as a one-page PDF, with names in any major Indian script."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from anyio import to_thread
from fastapi import Response
from fpdf import FPDF

from app.models import PaymentMethod

FONTS = Path(__file__).parent / "fonts"
# The Unicode block of each script to its font. Only the fonts that a PDF needs are loaded.
SCRIPTS = {
    (0x0900, 0x097F): "NotoSansDevanagari",
    (0x0980, 0x09FF): "NotoSansBengali",
    (0x0A00, 0x0A7F): "NotoSansGurmukhi",
    (0x0A80, 0x0AFF): "NotoSansGujarati",
    (0x0B00, 0x0B7F): "NotoSansOriya",
    (0x0B80, 0x0BFF): "NotoSansTamil",
    (0x0C00, 0x0C7F): "NotoSansTelugu",
    (0x0C80, 0x0CFF): "NotoSansKannada",
    (0x0D00, 0x0D7F): "NotoSansMalayalam",
    # Arrows and mathematical signs, for question papers.
    (0x2190, 0x2BFF): "NotoSansMath",
}
METHODS = {
    PaymentMethod.CASH: "Cash",
    PaymentMethod.UPI: "UPI",
    PaymentMethod.CHEQUE: "Cheque",
    PaymentMethod.BANK_TRANSFER: "Bank transfer",
}


@dataclass
class ReceiptLine:
    description: str
    amount: Decimal


@dataclass
class Receipt:
    school: str
    name: str
    received_on: date
    student: str
    admission_number: str
    method: str
    reference: str | None
    lines: list[ReceiptLine]
    total: Decimal
    reversed_on: date | None


def money(amount: Decimal) -> str:
    """Groups digits the Indian way: 1,23,456.00."""
    whole, paise = f"{abs(amount):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head)
    return f"{'-' if amount < 0 else ''}₹{f'{groups},' if groups else ''}{tail}.{paise}"


def format_day(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def fallback_fonts(text: str) -> list[str]:
    return [
        font
        for (first, last), font in SCRIPTS.items()
        if any(first <= ord(character) <= last for character in text)
    ]


def draw_receipt(receipt: Receipt) -> bytes:
    pdf = FPDF(format=(148, 210))  # A5
    pdf.set_title(f"Receipt {receipt.name}")
    pdf.set_margin(14)
    pdf.add_page()
    pdf.add_font("NotoSans", fname=FONTS / "NotoSans-Regular.ttf")
    typed = [receipt.school, receipt.student, receipt.admission_number, receipt.reference or ""]
    fallbacks = fallback_fonts(" ".join(typed + [line.description for line in receipt.lines]))
    for font in fallbacks:
        pdf.add_font(font, fname=FONTS / f"{font}-Regular.ttf")
    pdf.set_font("NotoSans", size=16)
    pdf.set_fallback_fonts(fallbacks)
    pdf.set_text_shaping(True)

    def text(value: str, size: int = 10) -> None:
        pdf.set_font("NotoSans", size=size)
        pdf.multi_cell(0, size * 0.6, value, align="L", new_x="LMARGIN", new_y="NEXT")

    text(receipt.school, 16)
    text("Fee receipt", 12)
    if receipt.reversed_on:
        pdf.set_text_color(163, 39, 31)
        text(
            f"REVERSED on {format_day(receipt.reversed_on)}. This receipt is not valid.",
            12,
        )
        pdf.set_text_color(0)
    pdf.ln(4)
    details = [
        ("Receipt number", receipt.name),
        ("Date", format_day(receipt.received_on)),
        ("Student", receipt.student),
        ("Admission number", receipt.admission_number),
        ("Paid by", METHODS[PaymentMethod(receipt.method)]),
    ]
    if receipt.reference:
        details.append(("Reference", receipt.reference))
    with pdf.table(
        details,
        borders_layout="NONE",
        col_widths=(5, 9),
        first_row_as_headings=False,
        line_height=6,
        text_align="LEFT",
    ):
        pass
    pdf.ln(4)
    rows = [("For", "Amount")]
    rows += [(line.description, money(line.amount)) for line in receipt.lines]
    rows.append(("Total received", money(receipt.total)))
    with pdf.table(
        rows,
        borders_layout="HORIZONTAL_LINES",
        col_widths=(5, 2),
        first_row_as_headings=False,
        line_height=8,
        text_align=("LEFT", "RIGHT"),
    ):
        pass
    return bytes(pdf.output())


async def receipt_response(receipt: Receipt) -> Response:
    # Drawing takes a moment, so it runs outside the event loop.
    content = await to_thread.run_sync(draw_receipt, receipt)
    name = re.sub(r"[^A-Za-z0-9-]", "-", receipt.name)
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="receipt-{name}.pdf"'},
    )
