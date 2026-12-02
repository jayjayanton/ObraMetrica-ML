# ObraMétrica public measurement preview

The original static estimator remains separate. Deploy this workspace as an isolated free Render service from the **private** ML repository's `deploy-review` branch, with the frozen checkpoint provisioned only in that private branch. Do not push the checkpoint, customer drawings, project JSONs, visualizations or private evaluation rows into the public application repo. The source-only main branch keeps the scripts and tests. `render-build.sh` installs pinned CPU dependencies and the verified native DWG converter, verifies the checkpoint hash, exports the original model to ONNX, checks prediction parity and removes the training runtime. There is no training in deployment.

- Build: `bash review_pilot/render-build.sh`
- Start: `cd review_pilot && test -s best_geometry.onnx && exec uvicorn web_server:app --host 0.0.0.0 --port "$PORT" --workers 1 --no-access-log --limit-concurrency 8`
- Environment: `OBRA_PUBLIC=1`, `PYTHON_VERSION=3.11.11`, `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`.
- Health: `/api/health`; do not route traffic until ready. The service needs a free-plan memory/cold-start check in the hosted environment.

The public preview is experimental, single modelspace DWG or DXF (ASCII or binary DXF), max 8 MiB, serialized short-lived workers, request and time limits, no permanent uploads or project database, same-origin requests and no public model-file route. Files are deleted after request processing; infrastructure limits and logs may apply. Do not upload confidential drawings, and do not claim certification or general production security. Resource limits are initial safeguards, not comprehensive authentication or abuse protection. The separate PredioAI API is not modified. DWG uploads use the checksum-pinned LibreDWG converter built during deployment, then the native CAD geometry engine. `/api/health` advertises converter readiness and supported formats. PDF/image recognition, independent validation and production access control remain future work.

## Material takeoff

Select and approve a room after confirming the scale. Floor areas exclude polygon holes. For wall finishes the user must provide an applicable wall-face length, actual finish height and confirmed deductions; the perimeter is a suggestion only. Paint adds coats and declared product coverage. Skirting uses applicable length and confirmed excluded gaps. Waste defaults to 10% but is editable. Package coverage and material prices per unit are optional. Package rounding is per item, not shared purchasing across rooms; labor, tax and supplier prices are excluded. The estimate list is session-local; export the CSV before leaving. Room geometry changes or revoked review invalidate affected entries. Saved review JSON preserves geometry, not the material list. No automatic wall heights/opening deductions are inferred.

`node tests/test_quantities.js` tests quantity arithmetic, holes, approval gates and mandatory measurements. `python -m unittest discover -s tests -p 'test_*.py'` runs geometry and HTTP guards with development dependencies; the private real-plan test is skipped without an explicit `REAL_PROJECT` local file. The ONNX build check compares both output heads to the exact PyTorch checkpoint before a public server can start. The local API and browser quantity workflow have been tested with an authorized drawing, but hosted performance and other drafting conventions require further validation.

## Deployment compatibility

The export substitutes explicit centered GroupNorm reductions only in an export copy of the frozen network. Both original PyTorch heads must still pass the unchanged atol/rtol 0.0002 check against the exported ONNX model on black, white, random and synthetic linework inputs. Runtime uses identical ONNX session options. Build then removes Torch and tests the actual bounded worker on a generated synthetic 6 × 4 m plan divided into two 12 m² rooms; no customer plan is published. The sample button submits that same synthetic DXF through the usual upload workflow. Model accuracy is not inferred from this smoke test.

## Direct DWG upload

The web upload accepts `.dwg` and `.dxf` directly, including drag and drop in the
GitHub Pages workspace. DWG signature checks run before native conversion. The
8 MiB input cap, serialized worker, 45-second native conversion limit, 85-second
request limit, and worker CPU/file limits remain in force. Each worker has its own
process group and request-scoped temporary directory; cancellation kills the
converter with the worker and then removes temporary files. The original DWG
SHA-256 and converted DXF SHA-256 are separate metadata fields. Returned rooms
remain unreviewed and scale confirmation remains required.

Before promoting a deployment, verify `dwg_conversion: ready` and both formats in
`/api/health`, then upload an actual DWG through `/api/analyze`. The build smoke
uses a generated DWG and must recover two 12 m² rooms without CNN inference.
See [DWG conversion verification](DWG_TESTING.md) for local commands and limits.
