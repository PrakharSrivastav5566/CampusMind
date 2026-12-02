"""ReportLab PDF generation for document summaries and interview assessment reports."""

import io
from typing import Any
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def _build_styles():
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "CampusTitle",
        parent=styles["Title"],
        fontSize=18,
        leading=22,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=6,
    )
    heading_style = ParagraphStyle(
        "CampusHeading",
        parent=styles["Heading2"],
        fontSize=12,
        leading=16,
        textColor=colors.HexColor("#0369a1"),
        spaceBefore=10,
        spaceAfter=4,
    )
    body_style = ParagraphStyle(
        "CampusBody",
        parent=styles["Normal"],
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#1e293b"),
        spaceAfter=4,
    )
    return title_style, heading_style, body_style


def generate_document_summary_pdf(title: str, original_filename: str, summary: dict[str, Any]) -> bytes:
    """Render a structured placement document summary as a downloadable PDF."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
    )
    title_style, heading_style, body_style = _build_styles()
    story = [
        Paragraph(f"CampusMind Document Summary: {escape(title)}", title_style),
        Paragraph(f"Source file: {escape(original_filename)}", body_style),
        Spacer(1, 6),
    ]

    if summary.get("executive_summary"):
        story.append(Paragraph("Executive Summary", heading_style))
        story.append(Paragraph(escape(str(summary["executive_summary"])), body_style))

    structured_fields = [
        ("Eligibility Criteria", summary.get("eligibility_criteria")),
        ("Important Dates", summary.get("important_dates")),
        ("Compensation / Package", summary.get("package_details")),
        ("Selection Process", summary.get("selection_process")),
        ("Required Documents", summary.get("required_documents")),
    ]
    for label, value in structured_fields:
        if value:
            story.append(Paragraph(label, heading_style))
            if isinstance(value, list):
                for item in value:
                    story.append(Paragraph(f"• {escape(str(item))}", body_style))
            else:
                story.append(Paragraph(escape(str(value)), body_style))

    key_notes = summary.get("key_notes") or []
    if key_notes:
        story.append(Paragraph("Concise Preparation Notes", heading_style))
        for note in key_notes:
            story.append(Paragraph(f"• {escape(str(note))}", body_style))

    doc.build(story)
    return buffer.getvalue()


def generate_interview_report_pdf(report: dict[str, Any]) -> bytes:
    """Render a completed mock interview assessment report as a downloadable PDF."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
    )
    title_style, heading_style, body_style = _build_styles()

    story = [
        Paragraph("CampusMind Voice Mock Interview Report", title_style),
        Paragraph(
            f"Category: {escape(str(report.get('category', '')).upper())} | "
            f"Overall Score: {escape(str(report.get('overall_score', 0)))} / 10",
            body_style,
        ),
    ]
    if report.get("topic"):
        story.append(Paragraph(f"Topic / Focus: {escape(str(report['topic']))}", body_style))
    story.append(Spacer(1, 6))

    if report.get("overall_summary"):
        story.append(Paragraph("Overall Assessment", heading_style))
        story.append(Paragraph(escape(str(report["overall_summary"])), body_style))

    for label, key in (
        ("Strengths", "strengths"),
        ("Areas for Improvement", "areas_for_improvement"),
        ("Preparation Recommendations", "recommendations"),
    ):
        items = report.get(key) or []
        if items:
            story.append(Paragraph(label, heading_style))
            for item in items:
                story.append(Paragraph(f"• {escape(str(item))}", body_style))

    qa_items = report.get("question_breakdown") or []
    if qa_items:
        story.append(Paragraph("Question-by-Question Evaluation", heading_style))
        table_data = [["#", "Question & Transcript", "Score", "Feedback"]]
        for item in qa_items:
            q_text = escape(str(item.get("question_text", "")))
            ans = escape(str(item.get("transcript", "")) or "(No response)")
            fb = escape(str(item.get("feedback", "")))
            score = f"{item.get('overall_score', 0)}/10"
            table_data.append(
                [
                    Paragraph(str(item.get("question_index", "")), body_style),
                    Paragraph(f"<b>Q:</b> {q_text}<br/><b>A:</b> {ans}", body_style),
                    Paragraph(score, body_style),
                    Paragraph(fb, body_style),
                ]
            )
        table = Table(table_data, colWidths=[12 * mm, 82 * mm, 18 * mm, 64 * mm])
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e0f2fe")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(table)

    doc.build(story)
    return buffer.getvalue()
