#!/usr/bin/env python3
"""Converte o relatório Markdown em HTML estilizado e gera o PDF via Chrome headless.

Somente LEITURA do .md; escrita apenas de RELATORIO_*.html e RELATORIO_*.pdf
neste mesmo diretório.

Uso:
    python3 scripts/md_para_html.py

Requisitos: Google Chrome/Chromium headless (usado como renderer de PDF).
"""
from __future__ import annotations

import html
import re
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPORT = HERE
MD = REPORT / "RELATORIO_CMF_SOBRECARGA_20261124.md"
OUT_HTML = REPORT / "RELATORIO_CMF_SOBRECARGA_20261124.html"
OUT_PDF = REPORT / "RELATORIO_CMF_SOBRECARGA_20261124.pdf"

CSS = """
:root { --green: #1B5E1B; --green2: #2E8B2E; --edge: #D8E4D8; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  font-family: "DejaVu Sans", "Noto Sans", Arial, sans-serif;
  font-size: 10.5pt; line-height: 1.55; color: #16181a;
  background: #ffffff; max-width: 190mm; margin: 0 auto; padding: 14mm 12mm 18mm;
}
h1 { font-size: 21pt; color: var(--green); line-height: 1.25; margin: 0 0 6px;
     border-bottom: 3px solid var(--green2); padding-bottom: 8px; }
h2 { font-size: 14.5pt; color: var(--green); margin: 26px 0 10px;
     border-left: 5px solid var(--green2); padding-left: 9px; }
h3 { font-size: 12pt; color: #24491f; margin: 20px 0 8px; }
h4 { font-size: 11pt; color: #333; margin: 16px 0 6px; }
p  { margin: 8px 0; text-align: justify; }
strong { color: #123f12; }
code { font-family: "DejaVu Sans Mono", Consolas, monospace; font-size: 9.3pt;
       background: #F1F6F1; border: 1px solid var(--edge); border-radius: 3px;
       padding: 0.5px 4px; color: #1a4d1a; }
pre { background: #F7FAF7; border: 1px solid var(--edge); border-left: 4px solid var(--green2);
      padding: 10px 12px; overflow-x: auto; font-size: 9pt; line-height: 1.4;
      white-space: pre-wrap; word-break: break-word; }
pre code { background: none; border: none; padding: 0; }
blockquote { margin: 12px 0; padding: 8px 14px; background: #F4F8F4;
             border-left: 4px solid var(--green2); color: #33443a; font-size: 9.8pt; }
blockquote p { margin: 4px 0; text-align: left; }
ul, ol { margin: 8px 0 8px 0; padding-left: 22px; }
li { margin: 3px 0; }
hr { border: none; border-top: 2px solid var(--edge); margin: 22px 0; }
table { border-collapse: collapse; width: 100%; margin: 12px 0 6px; font-size: 8.6pt; }
th { background: #1B5E1B; color: #fff; font-weight: bold; text-align: center;
     padding: 6px 7px; border: 1px solid #9BBF9B; }
td { padding: 5px 7px; border: 1px solid #C9DCC9; text-align: center;
     background: #fff; }
tr:nth-child(even) td { background: #F4F8F4; }
td:first-child, th:first-child { text-align: left; }
img { max-width: 100%; height: auto; display: block; margin: 14px auto;
      border: 1px solid var(--edge); }
figure { margin: 18px 0; page-break-inside: avoid; }
figcaption { font-size: 8.8pt; color: #555; text-align: center; margin-top: 5px; }
table, figure, h2, h3 { page-break-inside: avoid; }
a { color: #1B5E1B; }
"""


def inline(text: str) -> str:
    """Escapa HTML e aplica marcação inline do Markdown."""
    s = html.escape(text, quote=False)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
    s = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)",
               r'<figure><img src="\2" alt="\1"><figcaption>\1</figcaption></figure>', s)
    s = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", r'<a href="\2">\1</a>', s)
    return s


def table_html(lines: list[str]) -> str:
    def cells(line: str) -> list[str]:
        return [c.strip() for c in line.strip().strip("|").split("|")]

    head = cells(lines[0])
    body = [cells(l) for l in lines[2:]]
    out = ["<table><thead><tr>"]
    out += [f"<th>{inline(c)}</th>" for c in head]
    out.append("</tr></thead><tbody>")
    for row in body:
        out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def convert(md: str) -> str:
    lines = md.split("\n")
    out: list[str] = []
    i = 0
    in_code = False
    code_buf: list[str] = []
    para: list[str] = []
    list_type: str | None = None

    def flush_para():
        if para:
            out.append("<p>" + inline(" ".join(para)) + "</p>")
            para.clear()

    def close_list():
        nonlocal list_type
        if list_type:
            out.append(f"</{list_type}>")
            list_type = None

    while i < len(lines):
        line = lines[i]

        if in_code:
            if line.strip().startswith("```"):
                out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
                in_code, code_buf = False, []
            else:
                code_buf.append(line)
            i += 1
            continue

        if line.strip().startswith("```"):
            flush_para()
            close_list()
            in_code = True
            code_buf = []
            i += 1
            continue

        # tabela markdown
        if line.strip().startswith("|") and i + 1 < len(lines) and \
                re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            flush_para()
            close_list()
            tbl = [line]
            i += 1
            while i < len(lines) and lines[i].strip().startswith("|"):
                tbl.append(lines[i])
                i += 1
            out.append(table_html(tbl))
            continue

        stripped = line.strip()

        if not stripped:
            flush_para()
            close_list()
            i += 1
            continue

        if stripped == "---":
            flush_para()
            close_list()
            out.append("<hr>")
            i += 1
            continue

        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            flush_para()
            close_list()
            lvl = len(m.group(1))
            out.append(f"<h{lvl}>{inline(m.group(2))}</h{lvl}>")
            i += 1
            continue

        if stripped.startswith(">"):
            flush_para()
            close_list()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip().lstrip(">").strip())
                i += 1
            out.append("<blockquote><p>" + inline(" ".join(quote)) + "</p></blockquote>")
            continue

        m = re.match(r"^[-*]\s+(.*)$", stripped)
        if m:
            flush_para()
            if list_type != "ul":
                close_list()
                out.append("<ul>")
                list_type = "ul"
            out.append(f"<li>{inline(m.group(1))}</li>")
            i += 1
            continue

        m = re.match(r"^\d+\.\s+(.*)$", stripped)
        if m:
            flush_para()
            if list_type != "ol":
                close_list()
                out.append("<ol>")
                list_type = "ol"
            out.append(f"<li>{inline(m.group(1))}</li>")
            i += 1
            continue

        close_list()
        para.append(stripped)
        i += 1

    flush_para()
    close_list()
    if in_code:
        out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
    return "\n".join(out)


def main() -> None:
    md = MD.read_text(encoding="utf-8")
    body = convert(md)
    doc = (
        "<!DOCTYPE html>\n<html lang='pt-BR'><head><meta charset='utf-8'>"
        f"<title>Relatório Técnico-Científico CMF GreenRAN — 19/11/2026</title>"
        f"<style>{CSS}</style></head>\n<body>\n{body}\n</body></html>\n"
    )
    OUT_HTML.write_text(doc, encoding="utf-8")
    print("salvo:", OUT_HTML)

    cmd = [
        "google-chrome", "--headless", "--disable-gpu", "--no-sandbox",
        "--no-pdf-header-footer", f"--print-to-pdf={OUT_PDF}", OUT_HTML.as_uri(),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if res.returncode != 0 or not OUT_PDF.exists():
        print("ERRO na conversão para PDF:", res.returncode)
        print(res.stderr[-2000:])
        raise SystemExit(1)
    print("salvo:", OUT_PDF, f"({OUT_PDF.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
