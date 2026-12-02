"""Create an offline HTML graph report from contract_timing.py output."""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path


def load_rows(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("results", data) if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("Expected a JSON object containing a results list.")
    return [row for row in rows if isinstance(row, dict)]


def clause_count(row: dict) -> int:
    name = str(row.get("contract", ""))
    marker = "contract_"
    start = name.find(marker) + len(marker)
    end = name.find("-clauses", start)
    return int(name[start:end])


def svg_latency(rows: list[dict]) -> str:
    points = [r for r in rows if r.get("runtime_ms") is not None]
    width, height, left, bottom = 900, 360, 64, 42
    chart_w, chart_h = width - left - 20, height - bottom - 24
    max_x = max((clause_count(r) for r in rows), default=1)
    max_y = max((float(r["runtime_ms"]) for r in points), default=1)

    def xy(row: dict) -> tuple[float, float]:
        x = left + (clause_count(row) - 1) / max(1, max_x - 1) * chart_w
        y = 18 + (1 - float(row["runtime_ms"]) / max_y) * chart_h
        return x, y

    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Runtime by clause count">']
    parts.append(f'<line x1="{left}" y1="18" x2="{left}" y2="{height-bottom}" stroke="#98a2b3"/>')
    parts.append(f'<line x1="{left}" y1="{height-bottom}" x2="{width-20}" y2="{height-bottom}" stroke="#98a2b3"/>')
    parts.append(f'<text x="{width/2}" y="{height-5}" text-anchor="middle">Clause count</text>')
    parts.append(f'<text transform="translate(14 {height/2}) rotate(-90)" text-anchor="middle">Runtime (ms)</text>')
    color = "#0891b2"
    series = sorted(points, key=clause_count)
    if series:
        path = " ".join(f"{xy(r)[0]:.1f},{xy(r)[1]:.1f}" for r in series)
        parts.append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="2"/>')
        for row in series:
            x, y = xy(row)
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{color}"><title>{html.escape(row["contract"])}: {row["runtime_ms"]} ms</title></circle>')
        parts.append(f'<text x="{width-170}" y="28" fill="{color}">no preamble</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_status(rows: list[dict]) -> str:
    width, height, left, bottom = 900, 280, 64, 42
    chart_w, chart_h = width - left - 20, height - bottom - 24
    max_x = max((clause_count(r) for r in rows), default=1)
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Completed and failed contracts by clause count">']
    parts.append(f'<line x1="{left}" y1="18" x2="{left}" y2="{height-bottom}" stroke="#98a2b3"/>')
    parts.append(f'<line x1="{left}" y1="{height-bottom}" x2="{width-20}" y2="{height-bottom}" stroke="#98a2b3"/>')
    parts.append(f'<text x="{width/2}" y="{height-5}" text-anchor="middle">Clause count</text>')
    for row in rows:
        x = left + (clause_count(row) - 1) / max(1, max_x - 1) * chart_w
        y = 55 if row.get("status") == "complete" else 190
        color = "#16a34a" if row.get("status") == "complete" else "#dc2626"
        parts.append(f'<circle cx="{x:.1f}" cy="{y}" r="5" fill="{color}"><title>{html.escape(row.get("contract", ""))}: {html.escape(str(row.get("status", "")))}</title></circle>')
    parts.extend(['<text x="74" y="60" fill="#16a34a">complete</text>', '<text x="74" y="195" fill="#dc2626">failed / unavailable</text>', "</svg>"])
    return "".join(parts)


def make_report(rows: list[dict], source: Path) -> str:
    complete = [r for r in rows if r.get("status") == "complete"]
    failed = [r for r in rows if r.get("status") != "complete"]
    max_complete = max((clause_count(r) for r in complete), default=0)
    first_failure = min((clause_count(r) for r in failed), default=None)
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>LexGuard Contract Timing</title>
<style>body{{font-family:Arial,sans-serif;max-width:1000px;margin:32px auto;padding:0 20px;color:#202124}}h1{{margin-bottom:4px}}.muted{{color:#667085}}.stats{{display:flex;gap:12px;flex-wrap:wrap;margin:24px 0}}.stat{{border:1px solid #ddd;border-radius:8px;padding:14px;min-width:150px}}.value{{font-size:24px;font-weight:700}}section{{margin-top:30px;border-top:1px solid #ddd;padding-top:18px}}svg{{width:100%;height:auto;background:#fafafa;border:1px solid #eee}}.note{{background:#fff7ed;padding:12px;border-left:4px solid #f97316}}</style></head>
<body><h1>LexGuard contract runtime</h1><p class="muted">Source: {html.escape(str(source))}</p>
<div class="stats"><div class="stat">Total runs<div class="value">{len(rows)}</div></div><div class="stat">Completed<div class="value">{len(complete)}</div></div><div class="stat">Failed/unavailable<div class="value">{len(failed)}</div></div><div class="stat">Last successful clause count<div class="value">{max_complete}</div></div></div>
<section><h2>Runtime versus clause count</h2>{svg_latency(rows)}</section>
<section><h2>Completion boundary</h2>{svg_status(rows)}<p class="note">First observed failed/unavailable clause count: {first_failure if first_failure is not None else "none"}. This is an observed machine limit, not a universal limit.</p></section>
</body></html>"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, default=Path("results/contract-timing-report.html"))
    args = parser.parse_args()
    rows = load_rows(args.input)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(make_report(rows, args.input), encoding="utf-8")
    print(f"Wrote {args.output} from {len(rows)} runs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
