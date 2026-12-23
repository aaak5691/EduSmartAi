"""Draws a question paper or its answer key as an A4 PDF, in any major Indian script."""

import re
from functools import partial

from anyio import to_thread
from fastapi import Response
from fpdf import FPDF

from app.models import QuestionKind
from app.papers import KIND_NAMES, format_marks
from app.receipts import FONTS, fallback_fonts
from app.schemas import PaperContent, Question

SIZE = 11
LINE = 6
NUMBER_WIDTH = 10
MARKS_WIDTH = 20


class _Paper(FPDF):
    def __init__(self, heading: str, is_draft: bool) -> None:
        super().__init__(format="A4")
        self.is_draft = is_draft
        self.set_title(heading)
        self.set_margin(18)
        self.set_auto_page_break(True, margin=18)

    def header(self) -> None:
        if self.is_draft:
            self.set_font("NotoSans", size=9)
            self.set_text_color(163, 39, 31)
            self.cell(0, 6, "DRAFT, not approved", align="C", new_x="LMARGIN", new_y="NEXT")
            self.set_text_color(0)

    def footer(self) -> None:
        self.set_y(-14)
        self.set_font("NotoSans", size=9)
        self.cell(0, 6, f"Page {self.page_no()} of {{nb}}", align="C")

    def line_of_text(self, value: str, size: int = SIZE, align: str = "L") -> None:
        self.set_font("NotoSans", size=size)
        self.multi_cell(0, size * 0.55, value, align=align, new_x="LMARGIN", new_y="NEXT")

    def item(self, number: int, text: str, marks: str) -> None:
        """A numbered text with the marks at the right. It starts a new page if it would be cut,
        unless it is longer than a page."""
        self.set_font("NotoSans", size=SIZE)
        width = self.epw - NUMBER_WIDTH - MARKS_WIDTH
        height = self.multi_cell(width, LINE, text, align="L", dry_run=True, output="HEIGHT")
        assert isinstance(height, float)
        if self.will_page_break(height) and height < self.eph:
            self.add_page()
        page, top = self.page, self.get_y()
        self.cell(NUMBER_WIDTH, LINE, f"{number}.")
        self.set_x(self.w - self.r_margin - MARKS_WIDTH)
        self.cell(MARKS_WIDTH, LINE, marks, align="R")
        assert self.page == page
        self.set_xy(self.l_margin + NUMBER_WIDTH, top)
        self.multi_cell(width, LINE, text, align="L", new_x="LMARGIN", new_y="NEXT")
        self.ln(2.5)


def _question_text(question: Question) -> str:
    options = [f"({letter}) {option}" for letter, option in zip("ABCDEF", question.options)]
    return "\n".join([question.text, *options])


def _answer_text(question: Question) -> str:
    if question.options:
        return f"({question.answer}) {question.options['ABCDEF'.index(question.answer)]}"
    return question.answer


def draw_paper(
    school: str,
    class_name: str,
    subject: str,
    content: PaperContent,
    *,
    is_key: bool,
    is_draft: bool,
) -> bytes:
    pdf = _Paper(f"{content.title}{', answer key' if is_key else ''}", is_draft)
    pdf.add_font("NotoSans", fname=FONTS / "NotoSans-Regular.ttf")
    fallbacks = fallback_fonts(f"{school} {class_name} {subject} {content.model_dump_json()}")
    for font in fallbacks:
        pdf.add_font(font, fname=FONTS / f"{font}-Regular.ttf")
    pdf.set_font("NotoSans", size=SIZE)
    pdf.set_fallback_fonts(fallbacks, exact_match=False)
    pdf.set_text_shaping(True)
    pdf.add_page()

    pdf.line_of_text(school, 16, "C")
    pdf.line_of_text(content.title, 13, "C")
    if is_key:
        pdf.line_of_text("Answer key", 13, "C")
    pdf.ln(2)
    total = f"{content.total_marks.normalize():f}"
    pdf.line_of_text(f"Class: {class_name}")
    pdf.line_of_text(f"Subject: {subject}")
    pdf.line_of_text(f"Time: {content.duration_minutes} minutes")
    pdf.line_of_text(f"Maximum marks: {total}")
    pdf.ln(1)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.ln(3)
    if content.instructions and not is_key:
        pdf.line_of_text(f"Instructions\n{content.instructions}")
        pdf.ln(3)

    number = 0
    for letter, part in zip("ABCDEFGH", content.parts):
        # A heading is not left alone at the foot of a page.
        if pdf.will_page_break(30):
            pdf.add_page()
        heading = f"Section {letter}: {KIND_NAMES[QuestionKind(part.kind)]}"
        pdf.line_of_text(heading, 12)
        pdf.ln(2)
        for question in part.questions:
            number += 1
            text = _answer_text(question) if is_key else _question_text(question)
            pdf.item(number, text, format_marks(question.marks))
        pdf.ln(2)
    return bytes(pdf.output())


async def paper_response(
    school: str,
    class_name: str,
    subject: str,
    content: PaperContent,
    *,
    is_key: bool,
    is_draft: bool,
) -> Response:
    draw = partial(
        draw_paper, school, class_name, subject, content, is_key=is_key, is_draft=is_draft
    )
    # Drawing takes a moment, so it runs outside the event loop.
    pdf = await to_thread.run_sync(draw)
    name = re.sub(r"[^A-Za-z0-9]+", "-", content.title).strip("-").lower() or "question-paper"
    suffix = "-answer-key" if is_key else ""
    return Response(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}{suffix}.pdf"'},
    )
