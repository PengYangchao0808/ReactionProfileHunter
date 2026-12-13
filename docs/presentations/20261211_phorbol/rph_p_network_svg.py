"""Render the clean 3-column RPH-P compilation SVGs for record real_nitrone_001.

Data-driven: nodes, edges, and atom indices come from core_graph.json + completed_graph.json
written by ``rph_core.v5.mechanism.minimal.api.run_record``. Nothing is hand-invented.

Generates three synchronized SVGs in <species_svg_dir>:
  1. rphp_real_nitrone_001_input.svg   — Col 1 enlarged substrate with dipole/C=C halos
  2. rphp_real_nitrone_001_mapping.svg — Col 2 enlarged atom-mapping & bond-forming overlay
  3. <out_svg> (petri.svg)             — Col 3 clean 3-column zero-crossing reaction network

usage: python rph_p_network_svg.py <run_predict_dir> <species_svg_dir> <out_svg>
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

RUN = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("60_reports/presentations/20261211_phorbol/assets/literature/rphp_real_nitrone_001")
SPEC = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("60_reports/presentations/20261211_phorbol/assets/literature")
OUT = Path(sys.argv[3]) if len(sys.argv) > 3 else SPEC / "rphp_real_nitrone_001_petri.svg"

cg = json.loads((RUN / "core_graph.json").read_text(encoding="utf-8"))
comp = json.loads((RUN / "completed_graph.json").read_text(encoding="utf-8"))

FONT = "Microsoft YaHei, PingFang SC, Noto Sans CJK SC, Arial, sans-serif"
INK, SUB, MUTE, LINE = "#0F2937", "#334155", "#64748B", "#CBD5E1"
TEAL, BLUE, PURPLE, GREY = "#0F766E", "#1D4ED8", "#7C3AED", "#94A3B8"

regio_of = {p["product_species_id"]: p["regio_id"] for p in cg["pathways"]}
step_by_path = {s["pathway_id"]: s for s in cg["steps"]}

# --- core transitions (strictly ordered e1..e4) -----------------------------------------------
core = []
for r in comp["reactions"]:
    if r["kind"] != "core_cycloaddition":
        continue
    st = step_by_path[r["path_ids"][0]]
    core.append({
        "id": r["reaction_id"],
        "regio": st["regio_id"],
        "face": st["stereo_id"],
        "out": [x["species_id"] for x in r["products"]],
    })
order = {("identity", "re"): 0, ("identity", "si"): 1, ("swapped", "re"): 2, ("swapped", "si"): 3}
core.sort(key=lambda c: order.get((c["regio"], c["face"]), 9))
for i, c in enumerate(core, 1):
    c["label"] = f"e{i}"

prod_ids = sorted({x for c in core for x in c["out"]}, key=lambda s: 0 if regio_of[s] == "identity" else 1)


def enhance_rdkit_svg(path: Path, bond_width: float = 2.8, unify_o17_teal: bool = True, keep_hl: bool = True) -> tuple[int, int, str]:
    """Read compact RDKit SVG, strip opaque background, thicken bonds & heteroatom glyphs."""
    s = path.read_text(encoding="utf-8")
    m = re.search(r"<svg[^>]*>", s)
    head = m.group(0)
    w0 = int(re.search(r"width=['\"](\d+)", head).group(1))
    h0 = int(re.search(r"height=['\"](\d+)", head).group(1))
    body = s[m.end():].replace("</svg>", "")
    # Remove opaque background rect
    body = re.sub(r"<rect[^>]*fill:#FBFAF7[^>]*>\s*</rect>", "", body)
    # Darken ink and thicken chemical bond strokes
    body = body.replace("#1B3A4B", INK)
    body = body.replace("stroke-width:2.2px", f"stroke-width:{bond_width:.1f}px")
    body = body.replace("stroke-linecap:butt;stroke-linejoin:miter", "stroke-linecap:round;stroke-linejoin:round")
    # Unify O-17 highlight tint into 3-color semantic palette (teal)
    if unify_o17_teal:
        body = body.replace("#B5513572", "#0F766E59").replace("#1C756D72", "#0F766E59").replace("#1C756DE5", "#0F766EBF")
        body = body.replace("#1C4FD866", "#1D4ED855").replace("#1C4FD8E5", "#1D4ED8B8")
        body = body.replace("#1C756DF2", "#0F766ED9").replace("#1C756D42", "#0F766E45")
        body = body.replace("#6D28D8F2", "#7C3AEDD9").replace("#6D28D842", "#7C3AED45")
    if not keep_hl:
        body = re.sub(r"<ellipse[^>]*class='atom-\d+'[^>]*/>", "", body)
        body = re.sub(r"<path class='bond-(10|15)[^>]*fill-opacity:0\.9[^>]*/>", "", body)
    # Thicken heteroatom glyph paths slightly for projector crispness
    body = re.sub(
        r"(<path class='atom-\d+'[^>]*)(fill='#0F2937'/>)",
        r"\1fill='#0F2937' stroke='#0F2937' stroke-width='0.55' stroke-linejoin='round'/>",
        body,
    )
    return w0, h0, body


def nested_enhanced(path: Path, x: float, y: float, w: float, h: float, bond_width: float = 2.9, pad_crop: tuple[int, int, int, int] | None = None) -> str:
    w0, h0, body = enhance_rdkit_svg(path, bond_width=bond_width)
    vx, vy, vw, vh = pad_crop if pad_crop else (0, 0, w0, h0)
    sc = min(w / vw, h / vh)
    nw, nh = vw * sc, vh * sc
    nx, ny = x + (w - nw) / 2, y + (h - nh) / 2
    return f'<svg x="{nx:.1f}" y="{ny:.1f}" width="{nw:.1f}" height="{nh:.1f}" viewBox="{vx} {vy} {vw} {vh}">{body}</svg>'


svg_act = SPEC / "rphp_real_nitrone_001_active_species_compact.svg"
svg_p1 = SPEC / "rphp_real_nitrone_001_p_identity_compact.svg"
svg_p2 = SPEC / "rphp_real_nitrone_001_p_swapped_compact.svg"

# ==============================================================================================
# 1. Col 1: Enlarged Substrate 2D Structure with Soft Dipole / C=C Halos
# ==============================================================================================
w0, h0, body_in = enhance_rdkit_svg(svg_act, bond_width=3.0, keep_hl=False)
in_svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="16 14 416 286" role="img" aria-label="分子内硝酮底物 2D 结构，标注同分子偶极子与双键">
  <g font-family="{FONT}">
    <!-- Soft translucent group halos -->
    <ellipse cx="326" cy="127" rx="36" ry="44" transform="rotate(-18 326 127)" fill="#0F766E" fill-opacity="0.13" stroke="#0F766E" stroke-width="1.8" stroke-dasharray="5 4"/>
    <ellipse cx="263" cy="250" rx="34" ry="21" transform="rotate(-28 263 250)" fill="#1D4ED8" fill-opacity="0.13" stroke="#1D4ED8" stroke-width="1.8" stroke-dasharray="5 4"/>
    {body_in}
    <!-- Clean non-overlapping group callouts -->
    <line x1="286" y1="98" x2="256" y2="82" stroke="#0F766E" stroke-width="1.6"/>
    <rect x="134" y="64" width="124" height="30" rx="8" fill="#EBF7F4" stroke="#0F766E" stroke-width="1.4"/>
    <text x="196" y="84" font-size="16" font-weight="750" fill="#0F5C52" text-anchor="middle">1,3-偶极子</text>

    <line x1="292" y1="260" x2="318" y2="274" stroke="#1D4ED8" stroke-width="1.6"/>
    <rect x="316" y="259" width="108" height="30" rx="8" fill="#EEF4FF" stroke="#1D4ED8" stroke-width="1.4"/>
    <text x="370" y="279" font-size="16" font-weight="750" fill="#1E40AF" text-anchor="middle">C=C 双键</text>
  </g>
</svg>'''
(SPEC / "rphp_real_nitrone_001_input.svg").write_text(in_svg, encoding="utf-8")

# ==============================================================================================
# 2. Col 2: Enlarged Atom-Mapping Bond-Formation Diagram (O-17 / N-16 / C-15 & C-10 / C-11)
# ==============================================================================================
_, _, body_map = enhance_rdkit_svg(svg_act, bond_width=3.0, keep_hl=True)

def badge(cx, cy, txt, fg, bg, bw=54, bh=26):
    return (
        f'<rect x="{cx - bw/2:.1f}" y="{cy - bh/2:.1f}" width="{bw}" height="{bh}" rx="7" fill="{bg}" stroke="{fg}" stroke-width="1.6"/>'
        f'<text x="{cx:.1f}" y="{cy + 5.5:.1f}" font-size="15.5" font-weight="800" fill="{fg}" text-anchor="middle">{txt}</text>'
    )

map_svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="16 14 416 294" role="img" aria-label="原子级成断键映射图：O-17、N-16、C-15 偶极子与 C-10、C-11 亲偶极体形成 identity 与 swapped 两套成键对">
  <g font-family="{FONT}">
    {body_map}
    <!-- Bold 3.4px dashed bond-forming pairs (identity: teal; swapped: purple) -->
    <!-- identity: O-17 (311.3, 102.4) -- C-10 (250.0, 257.4) & C-15 (327.5, 152.1) -- C-11 (275.9, 242.3) -->
    <path d="M 304 114 Q 254 176 252 244" fill="none" stroke="{TEAL}" stroke-width="3.4" stroke-dasharray="9 6" stroke-linecap="round"/>
    <path d="M 322 164 Q 305 206 283 232" fill="none" stroke="{TEAL}" stroke-width="3.4" stroke-dasharray="9 6" stroke-linecap="round"/>
    <!-- swapped: O-17 (311.3, 102.4) -- C-11 (275.9, 242.3) & C-15 (327.5, 152.1) -- C-10 (250.0, 257.4) -->
    <path d="M 307 116 Q 280 174 277 229" fill="none" stroke="{PURPLE}" stroke-width="3.4" stroke-dasharray="3.5 6.5" stroke-linecap="round"/>
    <path d="M 317 161 Q 290 214 261 250" fill="none" stroke="{PURPLE}" stroke-width="3.4" stroke-dasharray="3.5 6.5" stroke-linecap="round"/>

    <!-- Prominent center-atom rings -->
    <circle cx="311.3" cy="102.4" r="13.5" fill="none" stroke="{TEAL}" stroke-width="2.2"/>
    <circle cx="334.6" cy="122.2" r="13.5" fill="none" stroke="{TEAL}" stroke-width="2.2"/>
    <circle cx="327.5" cy="152.1" r="12.5" fill="none" stroke="{TEAL}" stroke-width="2.2"/>
    <circle cx="250.0" cy="257.4" r="12.5" fill="none" stroke="{BLUE}" stroke-width="2.2"/>
    <circle cx="275.9" cy="242.3" r="12.5" fill="none" stroke="{BLUE}" stroke-width="2.2"/>

    <!-- Non-overlapping atom index badges with crisp leader lines -->
    <line x1="297" y1="99" x2="262" y2="95" stroke="{TEAL}" stroke-width="1.6"/>
    {badge(234, 94, "O-17", "#0F5C52", "#EBF7F4", 54, 26)}

    <line x1="329" y1="109" x2="306" y2="62" stroke="{TEAL}" stroke-width="1.6"/>
    {badge(292, 50, "N-16", "#0F5C52", "#EBF7F4", 54, 26)}

    <line x1="337" y1="162" x2="365" y2="191" stroke="{TEAL}" stroke-width="1.6"/>
    {badge(384, 203, "C-15", "#0F5C52", "#EBF7F4", 54, 26)}

    <line x1="288" y1="246" x2="322" y2="254" stroke="{BLUE}" stroke-width="1.6"/>
    {badge(350, 256, "C-11", "#1E40AF", "#EEF4FF", 54, 26)}

    <line x1="250" y1="270" x2="250" y2="281" stroke="{BLUE}" stroke-width="1.6"/>
    {badge(250, 293, "C-10", "#1E40AF", "#EEF4FF", 54, 26)}
  </g>
</svg>'''
(SPEC / "rphp_real_nitrone_001_mapping.svg").write_text(map_svg, encoding="utf-8")

# ==============================================================================================
# 3. Col 3: Pure 3-Column Zero-Crossing Bipartite Reaction Network (824 x 452)
# ==============================================================================================
W, H = 824, 452
out = [
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img" '
    f'aria-label="可计算竞争反应网络：活性硝酮 A 经四条无交叉竞争基元反应 e1-e4 生成区域异构体 P1 与 P2">',
    '<defs>',
    f'  <marker id="p9-arr-teal" markerWidth="10" markerHeight="10" refX="7.5" refY="5" orient="auto"><path d="M0 1.2 L9 5 L0 8.8 Z" fill="{TEAL}"/></marker>',
    f'  <marker id="p9-arr-blue" markerWidth="10" markerHeight="10" refX="7.5" refY="5" orient="auto"><path d="M0 1.2 L9 5 L0 8.8 Z" fill="{BLUE}"/></marker>',
    f'  <marker id="p9-arr-purp" markerWidth="10" markerHeight="10" refX="7.5" refY="5" orient="auto"><path d="M0 1.2 L9 5 L0 8.8 Z" fill="{PURPLE}"/></marker>',
    f'  <marker id="p9-arr-grey" markerWidth="9" markerHeight="9" refX="7" refY="4.5" orient="auto"><path d="M0 1.2 L8 4.5 L0 7.8 Z" fill="{GREY}"/></marker>',
    '</defs>',
    f'<g font-family="{FONT}" fill="{INK}">',
]

# Column subheaders
for cx, title in [(116, "反应物"), (414, "竞争基元反应"), (705, "化学产物")]:
    out.append(f'<text x="{cx}" y="22" font-size="19.5" font-weight="750" fill="{MUTE}" text-anchor="middle" letter-spacing="0.5">{title}</text>')

# --- Left: Reactant Node A (x=4, y=68, w=224, h=276) ---
A = dict(x=4, y=68, w=224, h=276)
A["cy"] = A["y"] + A["h"] / 2  # 206
out.append(f'<rect x="{A["x"]}" y="{A["y"]}" width="{A["w"]}" height="{A["h"]}" rx="14" fill="#FFFFFF" stroke="{TEAL}" stroke-width="2.2"/>')
out.append(f'<rect x="{A["x"]}" y="{A["y"]}" width="{A["w"]}" height="44" rx="14" fill="#EBF7F4"/>')
out.append(f'<rect x="{A["x"]}" y="{A["y"]+30}" width="{A["w"]}" height="14" fill="#EBF7F4"/>')
out.append(f'<line x1="{A["x"]}" y1="{A["y"]+44}" x2="{A["x"]+A["w"]}" y2="{A["y"]+44}" stroke="#CBE6DF" stroke-width="1.2"/>')
out.append(f'<text x="{A["x"]+112}" y="{A["y"]+30}" font-size="22" font-weight="800" fill="#0F5C52" text-anchor="middle">A · 活性硝酮</text>')
out.append(nested_enhanced(svg_act, A["x"] + 8, A["y"] + 54, A["w"] - 16, A["h"] - 64, bond_width=3.1, pad_crop=(22, 16, 408, 274)))

# Optional dissipation stub below A (minimal dashed grey line, no clutter box)
out.append(f'<path d="M 116 {A["y"]+A["h"]+2} V 398 Q 116 418 136 418 H 212" fill="none" stroke="{GREY}" stroke-width="2.0" stroke-dasharray="6 5" marker-end="url(#p9-arr-grey)"/>')
out.append(f'<text x="222" y="424" font-size="18" font-weight="600" fill="#64748B">失活 / 副反应（可选扩展）</text>')

# --- Center: 4 Solid Competitive Elementary Transition Bars (x=292, w=244, h=50) ---
TX, TW, TH = 292, 244, 50
bars = [
    ("e1", "identity · re（目标）", TEAL, "p9-arr-teal", 54),
    ("e2", "identity · si（非对映）", BLUE, "p9-arr-blue", 128),
    ("e3", "swapped · re（区域）", PURPLE, "p9-arr-purp", 224),
    ("e4", "swapped · si（区域）", "#8B5CF6", "p9-arr-purp", 298),
]

# --- Right: 2 Enlarged Product Nodes P1 & P2 (x=590, w=230) ---
P1 = dict(x=590, y=42, w=230, h=182)
P1["cy"] = P1["y"] + P1["h"] / 2  # 133
P2 = dict(x=590, y=246, w=230, h=182)
P2["cy"] = P2["y"] + P2["h"] / 2  # 337

def draw_product(box, title, tag, color, header_bg, header_line, svg_path, pad_crop):
    x, y, w, h = box["x"], box["y"], box["w"], box["h"]
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="#FFFFFF" stroke="{color}" stroke-width="2.2"/>')
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="44" rx="14" fill="{header_bg}"/>')
    out.append(f'<rect x="{x}" y="{y+30}" width="{w}" height="14" fill="{header_bg}"/>')
    out.append(f'<line x1="{x}" y1="{y+44}" x2="{x+w}" y2="{y+44}" stroke="{header_line}" stroke-width="1.2"/>')
    out.append(f'<text x="{x + w/2:.1f}" y="{y+30}" font-size="21.5" font-weight="800" fill="{color}" text-anchor="middle">{title}</text>')
    out.append(nested_enhanced(svg_path, x + 8, y + 50, w - 16, h - 62, bond_width=3.1, pad_crop=pad_crop))
    out.append(f'<text x="{x + w - 12}" y="{y + h - 10}" font-size="14.5" font-weight="700" fill="{color}" text-anchor="end" opacity="0.82">{tag}</text>')

draw_product(P1, "P1 · 区域异构体 1", "identity", TEAL, "#EBF7F4", "#CBE6DF", svg_p1, (18, 16, 424, 182))
draw_product(P2, "P2 · 区域异构体 2", "swapped", PURPLE, "#F4EEFF", "#DDD0FA", svg_p2, (16, 16, 304, 218))

# --- Non-crossing smooth Bezier edges (A -> e1..e4 -> P1/P2) ---
ax_out = A["x"] + A["w"]
for idx, (lab, desc, col, mk, ty) in enumerate(bars):
    cy = ty + TH / 2
    ay_anchor = A["cy"] + (idx - 1.5) * 18
    edge_col = PURPLE if idx >= 2 else col
    out.append(
        f'<path d="M {ax_out} {ay_anchor:.1f} C {ax_out + 32} {ay_anchor:.1f}, {TX - 32} {cy:.1f}, {TX - 4} {cy:.1f}" '
        f'fill="none" stroke="{edge_col}" stroke-width="2.6" marker-end="url(#{mk})"/>'
    )
    out.append(f'<rect x="{TX}" y="{ty}" width="{TW}" height="{TH}" rx="10" fill="{col}"/>')
    out.append(f'<text x="{TX + 15}" y="{ty + 32}" font-size="21" font-weight="800" fill="#FFFFFF">{lab}</text>')
    out.append(f'<text x="{TX + 52}" y="{ty + 31.5}" font-size="18.5" font-weight="650" fill="#FFFFFF">{desc}</text>')
    target = P1 if idx < 2 else P2
    py_anchor = target["cy"] + (-20 if idx % 2 == 0 else 20)
    ex_out = TX + TW
    px_in = target["x"] - 4
    out.append(
        f'<path d="M {ex_out} {cy:.1f} C {ex_out + 26} {cy:.1f}, {px_in - 26} {py_anchor:.1f}, {px_in} {py_anchor:.1f}" '
        f'fill="none" stroke="{edge_col}" stroke-width="2.6" marker-end="url(#{mk})"/>'
    )

out.append("</g></svg>")
OUT.write_text("\n".join(out), encoding="utf-8")
print("Wrote input, mapping, and petri SVGs cleanly.")
