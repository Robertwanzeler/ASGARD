#!/usr/bin/env python3
"""Generate IEEE/SBRC-style vector SVG, vector PDF, and 300-DPI PNG architecture figure for ASGARD."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
BRAIN = Path("/home/robert/.gemini/antigravity/brain/3893270e-02a5-4b51-9451-e1eaeff424f4")

SVG_CONTENT = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="880" viewBox="0 0 1120 880">
  <defs>
    <style>
      text { font-family: "Liberation Serif", "Times New Roman", "DejaVu Serif", Georgia, serif; fill: #111827; }
      .title { font-weight: 700; text-anchor: middle; }
      .label { text-anchor: middle; }
      .sub { font-size: 13.5px; fill: #1f2937; text-anchor: middle; }
      .box-white { fill: #ffffff; stroke: #111827; stroke-width: 1.7; }
      .box-blue { fill: #dcebfa; stroke: #4a7fb5; stroke-width: 1.6; }
      .box-inner-white { fill: #ffffff; stroke: #4a7fb5; stroke-width: 1.4; }
      .arrow { stroke: #9ca3af; stroke-width: 2.4; fill: none; }
    </style>
    <marker id="arrEnd" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto">
      <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#9ca3af" />
    </marker>
    <marker id="arrStart" viewBox="0 0 10 10" refX="1.5" refY="5" markerWidth="6" markerHeight="6" orient="auto">
      <path d="M 10 1.5 L 1 5 L 10 8.5 z" fill="#9ca3af" />
    </marker>
  </defs>

  <!-- Crisp white background -->
  <rect x="0" y="0" width="1120" height="880" fill="#ffffff" />

  <!-- Top Layer: SMO + Non-RT RIC -->
  <rect x="16" y="14" width="1088" height="88" rx="10" class="box-white" />
  <text x="560" y="37" font-size="18.5" class="title">Service Management and Orchestration (SMO) Framework</text>
  <rect x="28" y="47" width="1064" height="44" rx="8" class="box-white" />
  <text x="560" y="75" font-size="17" class="title">Non-Real Time RIC (Non-RT RIC) — Offline GPU Training (ARMD, Shadow, TA-SAM) &amp; Frozen Checkpoints</text>

  <!-- Arrow SMO <-> Near-RT RIC -->
  <line x1="560" y1="103" x2="560" y2="127" class="arrow" marker-start="url(#arrStart)" marker-end="url(#arrEnd)" />

  <!-- Main Container: Near-RT RIC -->
  <rect x="16" y="128" width="1088" height="646" rx="12" fill="#ffffff" stroke="#111827" stroke-width="2.0" />
  <text x="560" y="156" font-size="20" class="title">Near-Real Time Radio Intelligent Controller (Near-RT RIC) — ASGARD</text>

  <!-- Row 1: xApps (dashed) + Synchronous Gateway -->
  <rect x="34" y="172" width="710" height="66" rx="10" fill="#ffffff" stroke="#111827" stroke-width="1.6" stroke-dasharray="7 5" />
  <rect x="48" y="183" width="208" height="44" rx="8" class="box-white" />
  <text x="152" y="211" font-size="17.5" class="label">xApp-Slicer</text>

  <rect x="276" y="183" width="224" height="44" rx="8" class="box-white" />
  <text x="388" y="211" font-size="17.5" class="label">xApp-EnergySaver</text>

  <rect x="520" y="183" width="208" height="44" rx="8" class="box-white" />
  <text x="624" y="211" font-size="17.5" class="label">xApp-SLAGuard</text>

  <rect x="766" y="173" width="318" height="64" rx="10" class="box-white" />
  <text x="925" y="200" font-size="17" class="title">Synchronous E2 Gateway</text>
  <text x="925" y="222" font-size="15" class="label">(t_sim_ms · 1 s Step)</text>

  <!-- Arrows Row 1 <-> Messaging Infrastructure -->
  <line x1="389" y1="239" x2="389" y2="269" class="arrow" marker-start="url(#arrStart)" marker-end="url(#arrEnd)" />
  <line x1="925" y1="238" x2="925" y2="269" class="arrow" marker-start="url(#arrStart)" marker-end="url(#arrEnd)" />

  <!-- Row 2: Messaging Infrastructure -->
  <rect x="34" y="270" width="1050" height="44" rx="8" class="box-white" />
  <text x="560" y="298" font-size="18" class="label">Messaging Infrastructure (E2SM-KPM / E2SM-RC · 1 s Simulated Clock)</text>

  <!-- Arrows Messaging Infrastructure <-> Conflict Mitigation & Database -->
  <line x1="273" y1="315" x2="273" y2="345" class="arrow" marker-start="url(#arrStart)" marker-end="url(#arrEnd)" />
  <line x1="815" y1="315" x2="815" y2="345" class="arrow" marker-start="url(#arrStart)" marker-end="url(#arrEnd)" />

  <!-- Row 3 Left: ASGARD Conflict Mitigation -->
  <rect x="34" y="346" width="478" height="410" rx="10" class="box-white" />
  <text x="273" y="374" font-size="18.5" class="title">ASGARD Conflict Mitigation</text>

  <!-- Sub-column 1: CD Agent + ARMD -->
  <rect x="48" y="388" width="208" height="352" rx="8" class="box-blue" />
  <text x="152" y="413" font-size="16.5" class="title">CD Agent + ARMD</text>

  <rect x="62" y="428" width="180" height="68" rx="7" class="box-inner-white" />
  <text x="152" y="458" font-size="17" class="title">DCD</text>
  <text x="152" y="480" class="sub">Direct Conflict</text>

  <rect x="62" y="504" width="180" height="68" rx="7" class="box-inner-white" />
  <text x="152" y="534" font-size="17" class="title">ICD</text>
  <text x="152" y="556" class="sub">Indirect Conflict</text>

  <rect x="62" y="580" width="180" height="68" rx="7" class="box-inner-white" />
  <text x="152" y="610" font-size="17" class="title">ImCD</text>
  <text x="152" y="632" class="sub">Implicit Conflict</text>

  <rect x="62" y="656" width="180" height="68" rx="7" class="box-inner-white" />
  <text x="152" y="686" font-size="17" class="title">ARMD</text>
  <text x="152" y="708" class="sub">(GraphSAGE, τ = 0.6)</text>

  <!-- Sub-column 2: Anticipatory CR Agent -->
  <rect x="268" y="388" width="230" height="352" rx="8" class="box-blue" />
  <text x="383" y="413" font-size="16.5" class="title">Anticipatory CR Agent</text>

  <rect x="282" y="428" width="202" height="68" rx="7" class="box-inner-white" />
  <text x="383" y="458" font-size="16" class="title">Shadow Predictor</text>
  <text x="383" y="480" class="sub">(M=5 MLPs, μ &amp; σ)</text>

  <rect x="282" y="504" width="202" height="68" rx="7" class="box-inner-white" />
  <text x="383" y="534" font-size="16" class="title">Fail-Closed Gate</text>
  <text x="383" y="556" class="sub">(z_margin = 0.0)</text>

  <rect x="282" y="580" width="202" height="68" rx="7" class="box-inner-white" />
  <text x="383" y="610" font-size="16" class="title">TA-SAM Arbiter</text>
  <text x="383" y="632" class="sub">(Categorical PPO, γ=0.95)</text>

  <rect x="282" y="656" width="202" height="68" rx="7" class="box-inner-white" />
  <text x="383" y="686" font-size="15.5" class="title">Performance Mon.</text>
  <text x="383" y="708" class="sub">(PMon)</text>

  <!-- Arrow Conflict Mitigation <-> SDL / ControlLedger -->
  <line x1="513" y1="551" x2="545" y2="551" class="arrow" marker-start="url(#arrStart)" marker-end="url(#arrEnd)" />

  <!-- Row 3 Right: Shared Data Layer + ControlLedger (Database) -->
  <rect x="546" y="346" width="538" height="410" rx="10" class="box-white" />
  <line x1="584" y1="346" x2="584" y2="756" stroke="#111827" stroke-width="1.5" />
  <text x="570" y="551" font-size="17" class="label" transform="rotate(-90 570 551)">Shared Data Layer</text>
  <text x="834" y="374" font-size="18.5" class="title">ControlLedger (Database)</text>

  <!-- Database Top Box -->
  <rect x="598" y="390" width="472" height="80" rx="6" class="box-blue" />
  <text x="834" y="424" font-size="17.5" class="label">Recently Changed Parameters</text>
  <text x="834" y="448" class="sub">(Active Control Window · TTL = 5 s)</text>

  <!-- Database Middle Row -->
  <rect x="598" y="482" width="230" height="122" rx="6" class="box-blue" />
  <text x="713" y="524" font-size="17" class="label">Parameter Group</text>
  <text x="713" y="548" font-size="17" class="label">Definitions</text>
  <text x="713" y="574" class="sub">(Manual + ARMD)</text>

  <rect x="840" y="482" width="230" height="122" rx="6" class="box-blue" />
  <text x="955" y="524" font-size="17" class="label">Recently Changed</text>
  <text x="955" y="548" font-size="17" class="label">Parameter Groups</text>
  <text x="955" y="574" class="sub">(DCD / ICD Index)</text>

  <!-- Database Bottom Row -->
  <rect x="598" y="616" width="230" height="124" rx="6" class="box-blue" />
  <text x="713" y="658" font-size="16.5" class="label">RAN KPI Degradation</text>
  <text x="713" y="682" font-size="16.5" class="label">Occurrences</text>
  <text x="713" y="708" class="sub">(PMon Events)</text>

  <rect x="840" y="616" width="230" height="124" rx="6" class="box-blue" />
  <text x="955" y="658" font-size="16.5" class="label">7 Candidate Slots &amp;</text>
  <text x="955" y="682" font-size="16.5" class="label">Temporal State</text>
  <text x="955" y="708" class="sub">(Switch / Ping-Pong)</text>

  <!-- Arrow Near-RT RIC <-> RAN Nodes -->
  <line x1="560" y1="775" x2="560" y2="803" class="arrow" marker-start="url(#arrStart)" marker-end="url(#arrEnd)" />

  <!-- Bottom Layer: RAN Nodes -->
  <rect x="16" y="804" width="1088" height="60" rx="10" class="box-white" />
  <text x="560" y="840" font-size="17.5" class="title">RAN Nodes (ns-3.42 / mmWave-LENA: 1 LTE Anchor + 3 mmWave DUs · HW Bounds &amp; Physical CellSleep)</text>
</svg>
"""


def main() -> int:
    DOCS.mkdir(parents=True, exist_ok=True)
    BRAIN.mkdir(parents=True, exist_ok=True)
    svg_path = DOCS / "asgard_architecture_ieee.svg"
    pdf_path = DOCS / "asgard_architecture_ieee.pdf"
    png_stem = DOCS / "asgard_architecture_ieee"
    png_path = DOCS / "asgard_architecture_ieee.png"
    brain_png = BRAIN / "asgard_architecture_ieee.png"

    svg_path.write_text(SVG_CONTENT, encoding="utf-8")

    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
@page {{ size: 1120px 880px; margin: 0; }}
html, body {{ margin: 0; padding: 0; width: 1120px; height: 880px; overflow: hidden; background: #fff; }}
svg {{ display: block; width: 1120px; height: 880px; }}
</style></head><body>{SVG_CONTENT}</body></html>"""

    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as f:
        f.write(html)
        tmp_html = Path(f.name)

    try:
        subprocess.run(
            [
                "google-chrome",
                "--headless",
                "--disable-gpu",
                "--no-sandbox",
                "--no-pdf-header-footer",
                f"--print-to-pdf={pdf_path}",
                f"file://{tmp_html}",
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        subprocess.run(
            ["pdftoppm", "-png", "-r", "300", "-singlefile", str(pdf_path), str(png_stem)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    finally:
        tmp_html.unlink(missing_ok=True)

    shutil.copy2(png_path, brain_png)
    print(f"Generated:\n  {svg_path}\n  {pdf_path}\n  {png_path}\n  {brain_png}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
