from __future__ import annotations

from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt, RGBColor


def write_verified_report_docx(output_path: Path, verified_json_path: Path) -> None:
    """Render the per-file verified JSON structure as a readable Word report."""
    import json

    report: dict[str, Any] = json.loads(verified_json_path.read_text(encoding="utf-8"))
    doc = Document()
    section = doc.sections[0]
    section.top_margin = Inches(0.65)
    section.bottom_margin = Inches(0.65)
    section.left_margin = Inches(0.75)
    section.right_margin = Inches(0.75)

    normal = doc.styles["Normal"]
    normal.font.name = "Aptos"
    normal.font.size = Pt(9)
    normal.paragraph_format.space_after = Pt(3)
    for style_name, size, color in (("Title", 22, "17365D"), ("Heading 1", 15, "17365D"), ("Heading 2", 11, "2F5597"), ("Heading 3", 9, "404040")):
        style = doc.styles[style_name]
        style.font.name = "Aptos Display" if style_name != "Heading 3" else "Aptos"
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor.from_string(color)

    title = doc.add_paragraph(style="Title")
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.add_run("Verified Database QA Report")
    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    subtitle.add_run(str(report.get("file") or "Source file")).bold = True

    summary = report.get("summary") or {}
    _label_value(doc, "Overall status", report.get("overall_status", "UNKNOWN"))
    _label_value(doc, "Records", report.get("total_records", 0))
    _label_value(doc, "Checks", summary.get("total_checks", 0))
    _label_value(doc, "Passed", summary.get("passed_checks", 0))
    _label_value(doc, "Failed", summary.get("failed_checks", 0))

    for record in report.get("records", []):
        rec_no = record.get("record_index", "?")
        rec_id = record.get("id") or "ID unavailable"
        doc.add_heading(f"Record {rec_no} — {rec_id}", level=1)
        locator = record.get("source_locator") or {}
        _label_value(doc, "Source file", locator.get("source_file", report.get("file")))
        _label_value(doc, "JSON record", locator.get("json_path"))
        if locator.get("search_text"):
            _label_value(doc, "Find in source", locator["search_text"])
        tables = record.get("tables") or []
        if not tables:
            doc.add_paragraph("No database checks were recorded for this source record.")
        for table in tables:
            doc.add_heading(str(table.get("table") or "Database Checks"), level=2)
            for check in table.get("fields") or []:
                field_name = str(check.get("field") or "Check")
                doc.add_heading(field_name, level=3)
                _label_value(doc, "JSON source", _display(check.get("json_source")))
                key = check.get("database_key")
                _label_value(doc, "Database key", _display(key))
                _label_value(doc, "Database value", _display(check.get("database_value")))
                if check.get("resolved_key") is not None:
                    _label_value(doc, "Resolved key", _display(check["resolved_key"]))
                if "corresponding_id_number" in check:
                    _label_value(doc, "Corresponding ID number", check["corresponding_id_number"])
                status = str(check.get("status") or "UNKNOWN")
                status_p = doc.add_paragraph()
                run = status_p.add_run(f"Status: {status}")
                run.bold = True
                run.font.color.rgb = RGBColor.from_string("008000" if status == "PASS" else "C00000" if status in {"FAILED", "FAIL"} else "7F6000")
                if check.get("mapping_status"):
                    _label_value(doc, "Mapping status", check["mapping_status"])
                if check.get("value_status"):
                    _label_value(doc, "Value status", check["value_status"])
                _label_value(doc, "Remarks", check.get("remarks"))
                check_locator = check.get("source_locator") or {}
                if check_locator.get("json_path"):
                    _label_value(doc, "Source location", check_locator["json_path"] + (f" | search: {check_locator['search_text']}" if check_locator.get("search_text") else ""))

    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.add_run("Barkr Database QA | Generated from the per-file verified report")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(output_path)


def _label_value(doc, label: str, value: Any) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.12)
    lead = p.add_run(f"{label}: ")
    lead.bold = True
    p.add_run(_display(value))


def _display(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, (dict, list)):
        import json
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)
