# ObraMétrica ML — private research engine (v0.1)

Private commercial research code for the public ObraMétrica pilot. **Not a trained, validated product.** No customer files, Swiss raw data, checkpoints, or tokens are committed.

## Dataset and license

Standfest, M., Franzen, M., Schröder, Y., Gonzalez Medina, L., Villanueva Hernandez, Y., Buck, J. H., Tan, Y.-L., Niedzwiecka, M., & Colmegna, R. (2023). *Swiss Dwellings: A large dataset of apartment models including aggregated geolocation-based simulation results* (v3.0.0). Archilyse AG, Zenodo. https://doi.org/10.5281/zenodo.7788422. CC BY 4.0: https://creativecommons.org/licenses/by/4.0/. Derived inputs and masks are modified/rasterized versions; retain attribution in redistributed data/model documentation. Official file: `swiss-dwellings-v3.0.0.zip`, MD5 `3b7915ecd5bf8e492a3e78c598b74123`. Commercial reuse is allowed subject to license terms; other dependencies/converters need their own licensing review. Do not use CubiCasa5K assets without applicable commercial rights.

## Install and train

Python 3.11+, adequate disk space (archive ~932 MB, CSV + SQLite + derived rasters several GB), preferably GPU for full CNN training. CPU is sufficient for small smoke tests. From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m pytest -q
python -m obraml.data download data/swiss-dwellings.zip
python -m obraml.data stage data/swiss-dwellings.zip data/swiss.sqlite
python -m obraml.data prepare data/swiss.sqlite data/prepared --size 512
python -m obraml.train both data/prepared models --epochs 30 --batch 4
```

If the official download is obtained manually, stage that ZIP. `--max-floors` is only for smoke testing, not representative training. The hash split by `site_id` approximates 70/15/15; actual counts are logged and disjoint groups checked before training. Unknown room subtypes are masked with 255 rather than invented. Inspect `preparation.json` to refine the taxonomy after examining real data. Swiss `ROOM` remains unspecified, not assumed bedroom. Current geometric XGBoost baseline uses only features reproducible at inference (area, perimeter, compactness, aspect ratio, rectangularity, holes); does not use target/adjacent target, site IDs or Swiss-only simulations. It cannot classify rooms that have not been delineated. Later add a separately validated fixture detector and train with consistent fixture features. 

`geometries.csv` is streamed to SQLite; each site/building/floor is processed independently. The input uses separators, openings, fixed fixtures only, not room polygons or category labels. The target comprises semantic room masks plus a separate room-boundary mask. Very coarse floors are logged/skipped; a future tiled approach is needed for extensive buildings. Synthetic grayscale linework is not equivalent to the original Swiss or Ecuadorian drawings; domain shift is substantial. Training does not infer true scale from a raster. Multi-floor CAD layouts are separate views; multiple plans in one model space still need user separation. Open-plan shared spaces, overlapping area annotations, repeated same-class adjacent rooms, and holes need further validation.

CNN: U-Net with semantic and boundary heads, train-only class weighting, paired rotations/flips and intensity augmentation, validation IoU checkpoint selection. XGBoost: geometry-only baseline, weighted classes; held-out site-disjoint test macro-F1, classification report/confusion matrix. Reports saved as `models/cnn_report.json` and `models/xgb_report.json`. Neither synthetic results nor pixel IoU certify real-world quantity takeoff. Before release evaluate instance-level matching (IoU, precision/recall), room label F1, room area absolute/relative errors, per-class support, and manual correction time on authorized held-out Ecuadorian projects. Define acceptable tolerances with architects and contractors; calibrate scores and avoid payment activation before reliability is demonstrated.

## Local inference / future Pro integration

```bash
export OBRAML_MODELS=models
export OBRAML_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
uvicorn obraml.api:app --host 127.0.0.1 --port 8010
# local/private only; do not expose token to a browser or put it in git
curl -H "Authorization: Bearer $OBRAML_API_TOKEN" -F 'file=@sample.pdf' -F 'page=0' http://127.0.0.1:8010/v1/analyze
```

API loads trained checkpoints only; without them it returns 503. PDF (PDFium) renders selected page, JPG/PNG loads image, DXF renders selected CAD layout, DWG requires a separately installed, licensed compatible converter (ODA or LibreDWG). Unsupported CAD entities, viewports, complex blocks, model-space multiple floors and 3D projections have limitations. CAD labels are extracted directly; bilingual dictionary supplies independent evidence. No OCR model or trained fixture detector is included yet. `metres_per_pixel` is optional and must be explicitly calibrated, otherwise no square-metre estimate is returned. Results contain pixel coordinates, proposed room classes, model scores (uncalibrated), evidence/conflicts, holes and a base64 page render. `obraml.adapter.to_project(result)` converts valid simple polygons into the existing project schema, intentionally omits holes with warnings and resets scale confirmation. No automatic payment entitlement; integrate through server-side subscription checks and a server-to-server call, not via public frontend token. 

Before cloud deployment: isolate untrusted CAD/PDF converters in a resource-limited worker; add authenticated tenant access, quotas and entitlement verification, malware/parser hardening, per-job CPU/RAM/time limits, TLS, deletion policy, dependency and license review, observability without sensitive contents. No production deployment or recurring paid compute enabled. Never retain drawings or feedback for training without explicit permission. No architectural/regulatory certification.

## Status and tests

A small synthetic fixture with 9 site-disjoint floors and 27 labeled rooms exercises staging, rasterization, both training loops, inference, PDF and DXF parsing, and adapter. The synthetic smoke test is a software test, not scientific evidence. Full official data and Ecuador holdout have not been acquired/processed in this environment. Model weights and real metrics are intentionally absent. 
