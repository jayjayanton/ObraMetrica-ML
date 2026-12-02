# ObraMétrica — CAD space review (local pilot)

**Status:** experimental single-plan, modelspace DWG/DXF prototype. This source directory is not the public GitHub Pages site, and has not been deployed. It is intended for local/trusted-user testing only. It contains source code only; trained weights and customer drawings are intentionally excluded. Native CAD extraction does not require CNN weights. Optional research comparisons can use your private, verified `best_geometry.pt` checkpoint. The expected SHA-256 is `fd6fe88bbea738a714b3eb4d4d4886985be49e44b6635318535b2556ffec2da0`. The private review JSON is delivered separately. Do not distribute it or the real-plan screenshots without permission.

## Start locally (Windows)

Open PowerShell in `review_pilot`, the folder containing `server.py`, and run (Python 3.11 or 3.12 recommended):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe server.py
```

If your installed Python is 3.12, replace `-3.11` with `-3.12`. Installation downloads PyTorch and other dependencies. A GPU is not required. On macOS/Linux, use `python3 -m venv .venv` and `.venv/bin/python` instead. Open http://127.0.0.1:8765 in your browser. Keep the terminal open while using the local app. Do not bind to a public interface.

## Review a drawing

- Upload an authorized DWG or DXF, or open the separately delivered `ObraMetrica_Private_Review_Project.json` to inspect the existing real-plan candidates without rerunning inference.
- In Units, layers and preprocessing, confirm the drawing scale independently. Change the metres-per-unit override and assigned layer roles and reprocess if necessary. Reprocessing replaces the candidate project and discards edits; save before reprocessing.
- Select a space, inspect its calculated area and perimeter, source text, discrepancies, and review flags. Doors and CNN overlays can be toggled. Scroll to zoom; Alt-drag to pan.
- **Split:** select one room; click two points that form a line fully crossing the room. The geometry kernel conserves total area and reassociates source labels. A split is a proposed boundary, not automatically a physical wall.
- **Merge:** select adjoining regions; click Merge selected. Disjoint regions and invalid geometry are rejected. No invented connecting area.
- **Edit vertices:** drag an existing outer or inner ring vertex. Holes are retained; crossing or overlapping polygons are rejected. Draw space adds an omitted polygon. Rename and Remove are also available. Undo restores up to 30 prior states.
- Approve only after confirming units and reviewing the actual geometry. Approval is explicitly user-entered, not independent certification. Edits clear approval. The overlap check uses a 0.002 m² numerical tolerance. Export reviewed quantities to CSV; save the entire candidate project and edit history to JSON to resume later. Local project files should be treated as trusted; this is not a hardened multiuser service.

## Methodology

1. Layer-name/role heuristics distinguish wall hatches and lines, columns, opening/glazing blocks, floor lines, fixtures, annotations and unknowns. Unrecognized layers are excluded by default and can be reassigned. Fixture and furniture drawing detail is excluded from the structural graph and CNN input. Native CAD text is parsed (not raster OCR). Multiline annotation fragments are associated with the nearest matching area-label anchor, using annotation frames where available.
2. Build polygonized CAD faces from wall, floor, and glazing geometry and opening-axis hypotheses. Block-local X spans are a heuristic, not guaranteed door thresholds. Try a modest longer extension only for already ambiguous multi-label faces; accept partitions that preserve original coverage and label identity. Further semantic divisions are proposed along source-supported near-collinear floor/door lines, using anchor separation and source-line support. Printed area numbers are NOT used to optimize or resize a polygon. A 1 mm graph precision grid and curved-path sampling are approximations.
3. Preserve CAD candidates, including when the CNN fails to match a space. Use the frozen measurement-first CNN on cleaned structural linework, and calculate spatial agreement with each CAD candidate. Uncovered floor hatch shells and low-overlap CNN candidates are supplementary unreviewed suggestions. They may represent graphic masks or false positives; no automatic approval. Overlapping CNN suggestions are retained as a separate comparison layer rather than replacing CAD faces. Areas/perimeters are calculated from candidate polygons in metres.
4. Each candidate includes source, label IDs, geometric area/perimeter, flags, evidence, and review status. Manual corrections use Shapely and retain holes. Unknowns and unresolved merged labels stay visible. Wall surface estimates require wall heights, face conventions and opening deductions; this pilot does not derive these.

## One-file development result (not independent validation)

On the supplied private DXF, 14 printed area annotations were parsed, including the full bathroom and the multiline master-bedroom name. Previous exploratory hybrid: 9 individually associated labels, 5 within 5% of printed area. New pipeline: 12 individually associated labels, 10 within 5%, 2 remain merged. The small bathroom and gallery remain outside 5%. A manual demonstration split conserves the combined entrance/corridor area but is not counted in the automatic results. This file informed the new heuristics; it is a development case, not a held-out evaluation after these adjustments. Printed labels are not independently validated room polygons or actual physical dimensions. No CNN retraining; no claims of international/general accuracy.

## Tests

For the isolated native DWG converter, see [DWG conversion verification](DWG_TESTING.md)
for the pinned installer, regression checks, and real DWG round-trip command.

`python -m unittest discover -s tests -v` runs synthetic correction/role tests. Set environment variable `REAL_PROJECT` to the separately delivered private review JSON for the additional case test. The actual local DXF upload API and browser split/merge were also exercised during development. Browser test used an in-process API bridge because this execution environment blocks local browser navigation; production hosting and browser/network integration still need deployment testing.

## Scope limitations and next steps

One modelspace floor at a time. DWG and DXF uploads use the same bounded processing worker, with an 8 MiB input limit. DWG conversion requires the verified LibreDWG installation described in [DWG conversion verification](DWG_TESTING.md). Non-planar geometries, layout/viewport extraction, arbitrary CAD blocks, ambiguous layer semantics and unknown scales need further handling. Do not expose this local prototype as a public service before resource limits, authentication, project storage, file isolation, concurrency and security review. Evaluate on independent plans and Swiss-derived vector/DXF examples before making accuracy claims.
