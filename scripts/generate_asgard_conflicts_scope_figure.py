#!/usr/bin/env python3
"""Generate IEEE/SBRC-style conflict-scope & O-RAN hierarchy figure for ASGARD."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
BRAIN = Path("/home/robert/.gemini/antigravity/brain/3893270e-02a5-4b51-9451-e1eaeff424f4")

SVG_CONTENT = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="1160" height="660" viewBox="0 0 1160 660">
  <defs>
    <style>
      text { font-family: "Liberation Serif", "Times New Roman", "DejaVu Serif", Georgia, serif; fill: #111827; }
      .title { font-weight: 700; text-anchor: middle; }
      .label { text-anchor: middle; }
      .sub { font-size: 13px; fill: #1f2937; text-anchor: middle; }
      .box-white { fill: #ffffff; stroke: #111827; stroke-width: 1.7; }
      .box-blue { fill: #dcebfa; stroke: #4a7fb5; stroke-width: 1.4; }
      .grey-line { stroke: #9ca3af; stroke-width: 2.0; fill: none; }
    </style>
    <marker id="arrPurple" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
      <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#7e22ce" />
    </marker>
    <marker id="arrBlue" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
      <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#2563eb" />
    </marker>
    <marker id="arrGreen" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
      <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#16a34a" />
    </marker>
    <marker id="arrRed" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
      <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#dc2626" />
    </marker>
  </defs>

  <!-- Outer Frame -->
  <rect x="0" y="0" width="1160" height="660" fill="#ffffff" />
  <rect x="8" y="8" width="1144" height="644" fill="#ffffff" stroke="#111827" stroke-width="1.2" />

  <!-- Bottom & Left Offline Feedback Rail -->
  <path d="M 225 114 L 72 114 L 72 624 L 706 624 L 706 596" class="grey-line" />
  <line x1="314" y1="624" x2="314" y2="596" class="grey-line" />
  <rect x="88" y="610" width="380" height="24" fill="#ffffff" />
  <text x="278" y="627" font-size="14.5" class="label">offline telemetry &amp; dataset collection (1 s CSV · manifest.json)</text>

  <!-- Purple Dashed Scope: Non-RT <-> Near-RT -->
  <rect x="118" y="132" width="784" height="296" fill="none" stroke="#7e22ce" stroke-width="2.4" stroke-dasharray="9 7" />
  <line x1="185" y1="132" x2="145" y2="78" stroke="#7e22ce" stroke-width="2.0" marker-end="url(#arrPurple)" />
  <text x="115" y="42" font-size="15.5" font-weight="700" text-anchor="middle" style="fill:#6b21a8">Non-RT ↔ Near-RT interface</text>
  <text x="115" y="63" font-size="14" font-weight="700" text-anchor="middle" style="fill:#6b21a8">(offline checkpoints vs. 1 s control)</text>

  <!-- Top Center SMO + Non-RT RIC -->
  <rect x="225" y="42" width="570" height="144" rx="12" class="box-white" />
  <text x="510" y="67" font-size="17" class="title">Service Management and Orchestration (SMO) Framework</text>

  <rect x="250" y="79" width="520" height="94" rx="10" class="box-white" />
  <text x="510" y="102" font-size="16.5" class="title">Non-Real Time RIC (GPU Offline Training)</text>

  <!-- Blue Dotted Box inside Non-RT RIC -->
  <rect x="270" y="113" width="480" height="50" rx="7" fill="#ffffff" stroke="#3b82f6" stroke-width="2.2" stroke-dasharray="4 4" />
  <rect x="284" y="122" width="144" height="32" rx="6" class="box-white" />
  <text x="356" y="143" font-size="14" class="label">ARMD (GraphSAGE)</text>
  <rect x="442" y="122" width="136" height="32" rx="6" class="box-white" />
  <text x="510" y="143" font-size="14" class="label">Shadow (M=5)</text>
  <rect x="592" y="122" width="144" height="32" rx="6" class="box-white" />
  <text x="664" y="143" font-size="14" class="label">TA-SAM (PPO)</text>

  <!-- Blue Callout Top-Right -->
  <line x1="750" y1="136" x2="906" y2="76" stroke="#2563eb" stroke-width="2.0" marker-end="url(#arrBlue)" />
  <text x="1025" y="42" font-size="15.5" font-weight="700" text-anchor="middle" style="fill:#2563eb">Non-RT RIC Offline Pipeline</text>
  <text x="1025" y="63" font-size="14" font-weight="700" text-anchor="middle" style="fill:#2563eb">(rApp off critical path · train / val)</text>

  <!-- Connectors SMO -> Near-RT RIC -->
  <path d="M 510 186 L 510 230 M 314 230 L 706 230 M 314 230 L 314 254 M 706 230 L 706 254" class="grey-line" />
  <rect x="352" y="191" width="316" height="36" fill="#ffffff" />
  <text x="510" y="206" font-size="14.5" class="label">frozen checkpoints (ARMD, Shadow, TA-SAM)</text>
  <text x="510" y="224" font-size="14.5" class="label">&amp; scenario configuration (train / val disjoint)</text>

  <!-- Green Dotted Box: Multi-DU Near-RT RIC Scope -->
  <rect x="136" y="242" width="748" height="170" fill="none" stroke="#16a34a" stroke-width="2.2" stroke-dasharray="4 4" />
  <line x1="720" y1="242" x2="908" y2="168" stroke="#16a34a" stroke-width="2.0" marker-end="url(#arrGreen)" />
  <text x="1025" y="135" font-size="15.5" font-weight="700" text-anchor="middle" style="fill:#15803d">inter-DU / multi-cell scope</text>
  <text x="1025" y="156" font-size="14" font-weight="700" text-anchor="middle" style="fill:#15803d">(3 mmWave DUs + 1 LTE Anchor)</text>

  <!-- Left Near-RT RIC Block (DU 2, DU 3) -->
  <rect x="152" y="254" width="324" height="144" rx="10" class="box-white" />
  <text x="314" y="276" font-size="16" class="title">Near-Real Time RIC (ASGARD)</text>
  <rect x="166" y="284" width="296" height="52" rx="6" fill="#ffffff" stroke="#dc2626" stroke-width="2.2" stroke-dasharray="4 4" />
  <rect x="174" y="294" width="88" height="32" rx="5" class="box-white" />
  <text x="218" y="315" font-size="13.5" class="label">xApp-Slicer</text>
  <rect x="268" y="294" width="96" height="32" rx="5" class="box-white" />
  <text x="316" y="315" font-size="13.5" class="label">EnergySaver</text>
  <rect x="370" y="294" width="84" height="32" rx="5" class="box-white" />
  <text x="412" y="315" font-size="13.5" class="label">SLAGuard</text>
  <rect x="166" y="344" width="296" height="42" rx="6" class="box-blue" />
  <text x="314" y="370" font-size="12.5" class="title">ARMD + CMF + Shadow + Gate + TA-SAM</text>

  <!-- Ellipsis between Near-RT RIC blocks -->
  <circle cx="496" cy="326" r="2.6" fill="#111827" />
  <circle cx="510" cy="326" r="2.6" fill="#111827" />
  <circle cx="524" cy="326" r="2.6" fill="#111827" />

  <!-- Right Near-RT RIC Block (DU 4) -->
  <rect x="544" y="254" width="324" height="144" rx="10" class="box-white" />
  <text x="706" y="276" font-size="16" class="title">Near-Real Time RIC (ASGARD)</text>
  <rect x="558" y="284" width="296" height="52" rx="6" fill="#ffffff" stroke="#dc2626" stroke-width="2.2" stroke-dasharray="4 4" />
  <rect x="566" y="294" width="88" height="32" rx="5" class="box-white" />
  <text x="610" y="315" font-size="13.5" class="label">xApp-Slicer</text>
  <rect x="660" y="294" width="96" height="32" rx="5" class="box-white" />
  <text x="708" y="315" font-size="13.5" class="label">EnergySaver</text>
  <rect x="762" y="294" width="84" height="32" rx="5" class="box-white" />
  <text x="804" y="315" font-size="13.5" class="label">SLAGuard</text>
  <rect x="558" y="344" width="296" height="42" rx="6" class="box-blue" />
  <text x="706" y="370" font-size="12.5" class="title">ARMD + CMF + Shadow + Gate + TA-SAM</text>

  <!-- Red Callout Middle-Right -->
  <line x1="854" y1="306" x2="928" y2="262" stroke="#dc2626" stroke-width="2.0" marker-end="url(#arrRed)" />
  <text x="1025" y="223" font-size="15.5" font-weight="700" text-anchor="middle" style="fill:#dc2626">intra-Near-RT RIC conflicts</text>
  <text x="1025" y="244" font-size="13.5" font-weight="700" text-anchor="middle" style="fill:#dc2626">between xApps (DCD / ICD / ImCD)</text>

  <!-- Bottom RAN Connectors -->
  <line x1="314" y1="398" x2="314" y2="474" class="grey-line" />
  <rect x="204" y="429" width="220" height="22" fill="#ffffff" />
  <text x="314" y="445" font-size="14.5" class="label">near-real time control (t_sim_ms = 1 s)</text>

  <line x1="706" y1="398" x2="706" y2="474" class="grey-line" />
  <rect x="596" y="429" width="220" height="22" fill="#ffffff" />
  <text x="706" y="445" font-size="14.5" class="label">near-real time control (t_sim_ms = 1 s)</text>

  <!-- Left RAN Group -->
  <rect x="176" y="462" width="276" height="134" fill="none" stroke="#9ca3af" stroke-width="2.0" stroke-dasharray="7 5" />
  <rect x="186" y="474" width="256" height="38" rx="7" class="box-white" />
  <text x="314" y="498" font-size="14.5" class="title">RAN Nodes (mmWave DU 2, DU 3)</text>
  <line x1="314" y1="512" x2="314" y2="544" class="grey-line" />
  <rect x="266" y="517" width="96" height="20" fill="#ffffff" />
  <text x="314" y="532" font-size="14" class="label">radio access</text>
  <rect x="196" y="544" width="236" height="38" rx="7" class="box-white" />
  <text x="314" y="569" font-size="15" class="label">Users (4K Cameras + Sensors)</text>

  <!-- Ellipsis between RAN groups -->
  <circle cx="496" cy="530" r="2.6" fill="#111827" />
  <circle cx="510" cy="530" r="2.6" fill="#111827" />
  <circle cx="524" cy="530" r="2.6" fill="#111827" />

  <!-- Right RAN Group -->
  <rect x="568" y="462" width="276" height="134" fill="none" stroke="#9ca3af" stroke-width="2.0" stroke-dasharray="7 5" />
  <rect x="578" y="474" width="256" height="38" rx="7" class="box-white" />
  <text x="706" y="498" font-size="14.5" class="title">RAN Node (DU 4 + LTE Anchor)</text>
  <line x1="706" y1="512" x2="706" y2="544" class="grey-line" />
  <rect x="658" y="517" width="96" height="20" fill="#ffffff" />
  <text x="706" y="532" font-size="14" class="label">radio access</text>
  <rect x="588" y="544" width="236" height="38" rx="7" class="box-white" />
  <text x="706" y="569" font-size="15" class="label">Users (4K Cameras + Sensors)</text>
</svg>
"""


def main() -> int:
    DOCS.mkdir(parents=True, exist_ok=True)
    BRAIN.mkdir(parents=True, exist_ok=True)
    svg_path = DOCS / "asgard_conflicts_scope_ieee.svg"
    pdf_path = DOCS / "asgard_conflicts_scope_ieee.pdf"
    png_stem = DOCS / "asgard_conflicts_scope_ieee"
    png_path = DOCS / "asgard_conflicts_scope_ieee.png"
    brain_png = BRAIN / "asgard_conflicts_scope_ieee.png"

    svg_path.write_text(SVG_CONTENT, encoding="utf-8")

    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
@page {{ size: 1160px 660px; margin: 0; }}
html, body {{ margin: 0; padding: 0; width: 1160px; height: 660px; overflow: hidden; background: #fff; }}
svg {{ display: block; width: 1160px; height: 660px; }}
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
