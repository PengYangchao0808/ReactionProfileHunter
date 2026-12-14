# Backup notes: Phorbol presentation (20261211_phorbol)

Off-machine backup of the HTML/PDF deck that was accidentally deleted and recovered on 2026-12-13.
Restore with `git clone --branch backup/phorbol-presentation-20261213 <repo>` and take `docs/presentations/20261211_phorbol/`.

## What is here

- 100 files copied byte-exact from
  `E:\Calculations\AI4S_ML_Studys\Phobol\60_reports\presentations\20261211_phorbol`
  (`.gitattributes` forces `* -text`, so hashes survive a round trip).
- `BACKUP_SHA256SUMS` lists the SHA-256 of every file as it was on the workstation.
- `recovery_1213/` is the recovered snapshot as found (its own `manifest.sha256` does not match the
  files next to it; the matching `index2.html` is the top-level one).
- The deck itself is `index2.html` + `index2.pdf` (15 slides, 16:9); there is no .pptx.

## Revisions

- 2026-12-13 first push: snapshot as recovered.
- 2026-12-13 second push: slide P07 (methodology overview) rebuilt into a three-layer layout with
  focused 16:10 figure crops (`_p7_crop_figs.py`, crops kept in `assets/literature/p7_crop*.png`),
  `index2.pdf` re-exported, `manifest.sha256` refreshed,
  `assets/literature/slide07_render_1920x1080.png` added. `_p7_rebuild.py` is the one-shot patch
  that was applied (record only; it asserts the pre-edit structure).
- 2026-12-13 third push: slide P11 (RPH-F feature engine) de-duplicated (no card sub-headings or
  theory-source rows, 2x2 keyword grid, one-line computational source, one-line interface chain,
  PCCP 2020 added to the footer); `index2.pdf` re-exported, `manifest.sha256` refreshed,
  `assets/literature/slide11_render_1920x1080.png` replaced, `_p11_rebuild.py` added (record only).
- 2026-12-13 fourth push: slide P12 (RPH-M staged modelling) — the three SVG diagrams redrawn with
  no text collisions, one-line "选型逻辑" per stage, "强物理先验" label, total-yield coupling formula
  in the lock panel; `index2.pdf` re-exported, `manifest.sha256` refreshed,
  `assets/literature/slide12_render_1920x1080.png` replaced, `_p12_rebuild.py` added (record only).
- 2026-12-13 fifth push: slides P13 (closed-loop return band, card 04 vector icon, 3-tier scarcity
  funnel + `#phorbol-chemdraw-slot` placeholder frame, aligned bottom target strip) and P14 (fixed
  `鄄`→`郄` everywhere including speaker notes, redrew 3 SVGs with zero text collisions, 3-column
  aligned collaboration cards, trimmed bullets/takeaway/footer); `index2.pdf` re-exported,
  `manifest.sha256` refreshed, `slide13` & `slide14` renders updated, `_p13_rebuild_v2.py` and
  `_p14_rebuild.py` added (record only).
- 2026-12-13 sixth push: slide P10 (RPH-C) content upgrade against RPH@5562e3c and the local
  `40_data/v5_batch/_analysis` reports — new title and contributor credit, RPH V4 → RPH-C V5.1
  lanes, L4 conformer benchmarks (13.22 h → 1.28 h; 23.4 h+ vs 13–17 min, lower-bound ~100×),
  reverse SE-GSM diagram, multi-fidelity budget strip, provenance in the speaker notes;
  `index2.pdf` re-exported, `manifest.sha256` refreshed, `slide10_render_1920x1080.png` added,
  `_p10_rebuild.py` added (record only). The pre-P10 deck is also archived on the workstation at
  `90_archive/20261213_p10_before/index2.html`.
- 2026-12-13 seventh push (whole-deck consistency pass): P7 module 01 header now carries the code
  `RPH-E`; speaker notes of P7 / P11 / P13 synced with the rebuilt pages; the 5 bare LFs introduced
  with the P13 subgrid CSS block normalised back to CRLF; `index2.pdf` re-exported,
  `manifest.sha256` refreshed, `slide07` render updated, `_consistency_fix_20261213.py` added.

## Deliberately not uploaded (repository is public)

Four third-party publisher full-text PDFs stay local only:
`assets/literature/ahneman_science_2018.pdf, flower.pdf, openchemie.pdf, stuyver.pdf`.
