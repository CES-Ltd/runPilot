#!/usr/bin/env python3
"""Generate RunPilot User Manual PDF from markdown using fpdf2 + Unicode TTF fonts."""

import re
import html as html_mod
from pathlib import Path

from fpdf import FPDF

FONT_DIR = "/System/Library/Fonts/Supplemental/"


class ManualPDF(FPDF):

    def __init__(self):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.set_auto_page_break(auto=True, margin=20)
        self._in_title_page = False
        self.section_title = ""

        self.add_font("Sans", "", FONT_DIR + "Arial.ttf", uni=True)
        self.add_font("Sans", "B", FONT_DIR + "Arial Bold.ttf", uni=True)
        self.add_font("Sans", "I", FONT_DIR + "Arial Italic.ttf", uni=True)
        self.add_font("Sans", "BI", FONT_DIR + "Arial Bold Italic.ttf", uni=True)
        self.add_font("Mono", "", FONT_DIR + "Courier New.ttf", uni=True)
        self.add_font("Mono", "B", FONT_DIR + "Courier New Bold.ttf", uni=True)

    def header(self):
        if self._in_title_page or self.page_no() <= 2:
            return
        self.set_font("Sans", "I", 8)
        self.set_text_color(120, 120, 120)
        self.cell(0, 8, "RunPilot User Manual v0.1.0", align="L")
        self.cell(0, 8, self.section_title, align="R", new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(200, 200, 200)
        self.line(10, self.get_y(), 200, self.get_y())
        self.ln(3)

    def footer(self):
        if self._in_title_page:
            return
        self.set_y(-15)
        self.set_font("Sans", "I", 8)
        self.set_text_color(150, 150, 150)
        self.cell(0, 10, f"Page {self.page_no()}", align="C")

    def title_page(self):
        self._in_title_page = True
        self.add_page()
        self.ln(50)

        self.set_font("Sans", "B", 36)
        self.set_text_color(20, 60, 120)
        self.cell(0, 18, "RunPilot", align="C", new_x="LMARGIN", new_y="NEXT")

        self.set_font("Sans", "", 18)
        self.set_text_color(80, 80, 80)
        self.cell(0, 12, "User Manual", align="C", new_x="LMARGIN", new_y="NEXT")

        self.ln(8)
        self.set_draw_color(20, 60, 120)
        self.set_line_width(0.8)
        self.line(60, self.get_y(), 150, self.get_y())
        self.ln(12)

        self.set_font("Sans", "", 14)
        self.set_text_color(60, 60, 60)
        self.cell(0, 8, "Edge-Compute SCADA Platform for Smart Factories", align="C", new_x="LMARGIN", new_y="NEXT")

        self.ln(6)
        self.set_font("Sans", "", 11)
        self.set_text_color(100, 100, 100)
        self.cell(0, 7, "Version 0.1.0", align="C", new_x="LMARGIN", new_y="NEXT")

        self.ln(40)

        # Feature highlights box
        self.set_fill_color(245, 247, 250)
        self.set_draw_color(200, 210, 225)
        box_x, box_w = 30, 150
        box_y = self.get_y()
        self.rect(box_x, box_y, box_w, 68, style="DF")

        self.set_xy(box_x + 5, box_y + 5)
        self.set_font("Sans", "B", 10)
        self.set_text_color(20, 60, 120)
        self.cell(box_w - 10, 6, "Platform Highlights", new_x="LMARGIN", new_y="NEXT")

        highlights = [
            "8 PLC protocol drivers (OPC-UA, Modbus, S7, EtherNet/IP, MELSEC, FINS, MQTT)",
            "Real-time 3-stage data pipeline with Protobuf wire format",
            "16 built-in workflow transforms incl. SPC (X-bar/R, EWMA, Cpk)",
            "11 output connectors (MQTT, Kafka, S3, Azure, AWS, GCP, InfluxDB, ...)",
            "AI-powered anomaly detection, RAG knowledge base, LLM agent",
            "Browser-based operator interface with role-based access control",
            "Docker Compose deployment with OT network isolation",
        ]
        self.set_font("Sans", "", 8.5)
        self.set_text_color(50, 50, 50)
        for h in highlights:
            self.set_x(box_x + 8)
            self.cell(4, 7, "•")
            self.cell(box_w - 16, 7, h, new_x="LMARGIN", new_y="NEXT")

        self._in_title_page = False

    def chapter_heading(self, level, text):
        sizes = {1: 18, 2: 14, 3: 11, 4: 10}
        size = sizes.get(level, 10)

        if level <= 2:
            self.section_title = text

        if level == 2:
            self.add_page()

        self.ln(4 if level > 2 else 2)
        self.set_font("Sans", "B", size)
        color = (20, 60, 120) if level <= 2 else (40, 40, 40)
        self.set_text_color(*color)
        self.multi_cell(0, size * 0.55, text, new_x="LMARGIN", new_y="NEXT")

        if level <= 2:
            self.set_draw_color(20, 60, 120) if level == 1 else self.set_draw_color(180, 190, 210)
            self.set_line_width(0.5 if level == 1 else 0.3)
            self.line(10, self.get_y() + 1, 200, self.get_y() + 1)
            self.ln(3)
        else:
            self.ln(2)

    def render_paragraph(self, text):
        self.set_font("Sans", "", 9.5)
        self.set_text_color(30, 30, 30)
        self._render_inline(text, base_size=9.5)
        self.ln(3)

    def _render_inline(self, text, base_size=9.5):
        text = html_mod.unescape(text)
        parts = re.split(r'(\*\*.*?\*\*|`[^`]+`|\*.*?\*)', text)
        for part in parts:
            if part.startswith("**") and part.endswith("**"):
                self.set_font("Sans", "B", base_size)
                self.write(base_size * 0.55, part[2:-2])
                self.set_font("Sans", "", base_size)
            elif part.startswith("`") and part.endswith("`"):
                self.set_font("Mono", "", base_size - 1)
                self.set_text_color(180, 40, 40)
                self.write(base_size * 0.55, part[1:-1])
                self.set_font("Sans", "", base_size)
                self.set_text_color(30, 30, 30)
            elif part.startswith("*") and part.endswith("*") and len(part) > 2:
                self.set_font("Sans", "I", base_size)
                self.write(base_size * 0.55, part[1:-1])
                self.set_font("Sans", "", base_size)
            else:
                self.write(base_size * 0.55, part)
        self.ln()

    def render_code_block(self, code, lang=""):
        self.ln(2)
        self.set_fill_color(245, 245, 248)
        self.set_draw_color(210, 210, 215)

        self.set_font("Mono", "", 7.5)
        lines = code.rstrip("\n").split("\n")

        line_h = 4.0
        block_h = len(lines) * line_h + 6
        if lang:
            block_h += 3

        if self.get_y() + block_h > 270:
            self.add_page()

        start_y = self.get_y()
        actual_h = min(block_h, 250)
        self.rect(12, start_y, 186, actual_h, style="DF")

        if lang:
            self.set_xy(14, start_y + 1)
            self.set_font("Sans", "I", 6.5)
            self.set_text_color(140, 140, 140)
            self.cell(0, 3, lang)
            self.set_xy(14, start_y + 5)
        else:
            self.set_xy(14, start_y + 2)

        self.set_font("Mono", "", 7.5)
        self.set_text_color(40, 40, 50)
        for line in lines:
            if self.get_y() > 270:
                self.add_page()
                self.set_fill_color(245, 245, 248)
                self.set_font("Mono", "", 7.5)
                self.set_text_color(40, 40, 50)
            self.set_x(14)
            if len(line) > 105:
                line = line[:102] + "..."
            self.cell(0, line_h, line, new_x="LMARGIN", new_y="NEXT")

        self.set_y(start_y + actual_h + 2)
        self.ln(2)

    def render_table(self, headers, rows):
        self.ln(2)
        if not headers:
            return

        n_cols = len(headers)
        avail_w = 186
        col_widths = self._compute_col_widths(headers, rows, avail_w)

        def _draw_header():
            self.set_font("Sans", "B", 8)
            self.set_fill_color(235, 240, 250)
            self.set_draw_color(180, 190, 210)
            self.set_text_color(20, 40, 80)
            for i, h in enumerate(headers):
                self.set_x(12 + sum(col_widths[:i]))
                self.cell(col_widths[i], 7, _clean(h), border=1, fill=True)
            self.ln(7)

        _draw_header()

        # Data rows
        self.set_font("Sans", "", 8)
        self.set_text_color(30, 30, 30)
        for ri, row in enumerate(rows):
            if self.get_y() > 265:
                self.add_page()
                _draw_header()
                self.set_font("Sans", "", 8)
                self.set_text_color(30, 30, 30)

            fill = ri % 2 == 1
            if fill:
                self.set_fill_color(250, 250, 252)
            else:
                self.set_fill_color(255, 255, 255)

            row_h = 7
            for i in range(n_cols):
                val = _clean(row[i].strip() if i < len(row) else "")
                self.set_x(12 + sum(col_widths[:i]))
                self.cell(col_widths[i], row_h, val, border=1, fill=fill)
            self.ln(row_h)

        self.ln(3)

    def _compute_col_widths(self, headers, rows, avail):
        n = len(headers)
        if n == 0:
            return []
        max_lens = []
        for i in range(n):
            col_max = len(headers[i])
            for row in rows:
                if i < len(row):
                    col_max = max(col_max, len(row[i]))
            max_lens.append(col_max)
        total = sum(max_lens) or 1
        widths = [max(18, (ml / total) * avail) for ml in max_lens]
        scale = avail / sum(widths)
        return [w * scale for w in widths]

    def render_bullet(self, text, indent=0):
        self.set_font("Sans", "", 9)
        self.set_text_color(30, 30, 30)
        x_start = 14 + indent * 6
        self.set_x(x_start)
        self.cell(4, 5, "•")
        text = _clean(text)
        self.multi_cell(186 - (x_start - 12) - 4, 5, text, new_x="LMARGIN", new_y="NEXT")
        self.ln(1)


def _clean(text):
    text = html_mod.unescape(text)
    text = re.sub(r'\*\*(.*?)\*\*', r'\1', text)
    text = re.sub(r'`([^`]+)`', r'\1', text)
    text = re.sub(r'\*(.*?)\*', r'\1', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)
    return text


def parse_and_render(md_text: str) -> ManualPDF:
    pdf = ManualPDF()
    pdf.set_margins(12, 15, 12)
    pdf.title_page()

    # TOC page
    pdf.add_page()
    pdf.section_title = "Table of Contents"
    pdf.set_font("Sans", "B", 16)
    pdf.set_text_color(20, 60, 120)
    pdf.cell(0, 12, "Table of Contents", align="L", new_x="LMARGIN", new_y="NEXT")
    pdf.set_draw_color(20, 60, 120)
    pdf.line(12, pdf.get_y() + 1, 200, pdf.get_y() + 1)
    pdf.ln(6)

    # Extract TOC — skip headings inside code blocks
    toc_entries = []
    in_code = False
    for line in md_text.split("\n"):
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = re.match(r'^(#{2,3})\s+(\d+\.\s+.+)$', line)
        if m:
            toc_entries.append((len(m.group(1)), m.group(2)))

    for level, title in toc_entries:
        indent = (level - 2) * 8
        size = 9.5 if level == 2 else 8.5
        style = "B" if level == 2 else ""
        pdf.set_font("Sans", style, size)
        color = (20, 60, 120) if level == 2 else (80, 80, 80)
        pdf.set_text_color(*color)
        pdf.set_x(14 + indent)
        clean_title = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', title)
        pdf.cell(0, 6, clean_title, new_x="LMARGIN", new_y="NEXT")

    # Render content — skip everything before first ## section
    lines = md_text.split("\n")
    i = 0
    # Skip to first numbered section heading (## 1. ...)
    while i < len(lines):
        if re.match(r'^## \d+\.', lines[i]):
            break
        i += 1
    in_code_block = False
    code_lines = []
    code_lang = ""
    in_table = False
    table_headers = []
    table_rows = []

    while i < len(lines):
        line = lines[i]

        # Code block toggle
        if line.startswith("```"):
            if not in_code_block:
                in_code_block = True
                code_lang = line[3:].strip()
                code_lines = []
            else:
                in_code_block = False
                pdf.render_code_block("\n".join(code_lines), code_lang)
                code_lines = []
                code_lang = ""
            i += 1
            continue

        if in_code_block:
            code_lines.append(line)
            i += 1
            continue

        # Table detection
        if "|" in line and not line.startswith("```"):
            cells = [c.strip() for c in line.split("|")]
            cells = [c for c in cells if c]

            if not in_table and i + 1 < len(lines) and re.match(r'^[\s|:-]+$', lines[i + 1]):
                in_table = True
                table_headers = cells
                table_rows = []
                i += 2
                continue
            elif in_table:
                if re.match(r'^[\s|:-]+$', line):
                    i += 1
                    continue
                table_rows.append(cells)
                if i + 1 >= len(lines) or "|" not in lines[i + 1]:
                    pdf.render_table(table_headers, table_rows)
                    in_table = False
                    table_headers = []
                    table_rows = []
                i += 1
                continue

        if in_table and "|" not in line:
            pdf.render_table(table_headers, table_rows)
            in_table = False
            table_headers = []
            table_rows = []

        # Headings
        heading_match = re.match(r'^(#{1,4})\s+(.+)$', line)
        if heading_match:
            level = len(heading_match.group(1))
            text = heading_match.group(2)
            text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)
            pdf.chapter_heading(level, text)
            i += 1
            continue

        # Horizontal rule
        if re.match(r'^---+$', line.strip()):
            i += 1
            continue

        # Bullet list
        bullet_match = re.match(r'^(\s*)[-*]\s+(.+)$', line)
        if bullet_match:
            indent = len(bullet_match.group(1)) // 2
            text = bullet_match.group(2)
            pdf.render_bullet(text, indent)
            i += 1
            continue

        # Numbered list
        numbered_match = re.match(r'^(\s*)\d+\.\s+(.+)$', line)
        if numbered_match:
            indent = len(numbered_match.group(1)) // 2
            text = numbered_match.group(2)
            pdf.render_bullet(text, indent)
            i += 1
            continue

        # Empty line
        if not line.strip():
            i += 1
            continue

        # Paragraph
        para_lines = [line]
        while i + 1 < len(lines):
            next_line = lines[i + 1]
            if (not next_line.strip() or
                next_line.startswith("#") or
                next_line.startswith("```") or
                next_line.startswith("- ") or
                next_line.startswith("* ") or
                re.match(r'^\d+\.', next_line) or
                re.match(r'^---', next_line) or
                ("|" in next_line and not next_line.startswith(" "))):
                break
            para_lines.append(next_line)
            i += 1

        para_text = " ".join(l.strip() for l in para_lines)
        if para_text.strip():
            pdf.render_paragraph(para_text)

        i += 1

    if in_table and table_headers:
        pdf.render_table(table_headers, table_rows)

    return pdf


def main():
    md_path = Path(__file__).parent / "USER_MANUAL.md"
    out_path = Path(__file__).parent / "RunPilot_User_Manual.pdf"

    md_text = md_path.read_text()
    pdf = parse_and_render(md_text)
    pdf.output(str(out_path))
    print(f"Generated: {out_path} ({out_path.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
