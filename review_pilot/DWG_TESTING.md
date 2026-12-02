# DWG conversion verification

The `/api/analyze` endpoint accepts DWG and DXF uploads, each up to 8 MiB.
DWG files are converted on the server inside the same isolated worker used for
geometry extraction. The website accepts the original DWG directly. The deployed
service must include the verified native converter; `/api/health` reports
`dwg_conversion` and `supported_formats`, and unavailable DWG conversion returns
HTTP 503 instead of accepting an unusable upload.

## Reproduce the check

From the repository root, with the Python dependencies in
`review_pilot/requirements-web.txt` installed (HTTP tests also use
`httpx==0.28.1`):

```bash
bash review_pilot/install_dwg_converter.sh
PYTHONPATH=review_pilot python -m unittest discover -s review_pilot/tests -p 'test_dwg_conversion.py' -v
PYTHONPATH=review_pilot OBRA_PUBLIC=1 python -m unittest discover -s review_pilot/tests -p 'test_web_api.py' -v
PYTHONPATH=. python review_pilot/smoke_dwg.py
```

The installer builds **GNU LibreDWG 0.15** from its official release archive,
verifies the published SHA-256 before extraction, and installs the converter
under `.cad/`. `OBRA_CAD_DIR` selects a different installation directory;
`DWG_CONVERTER_PATH` can override the decoder executable. The official GNU mirror
is used if the GitHub download fails. A checksum mismatch always stops the build.

- Release: https://github.com/LibreDWG/libredwg/releases/tag/0.15
- Archive SHA-256:
  `fa24ad4798fcb68ac3432bc6658f037a58d094bde764fa2ca32d86a25266b48d`
- The former `0.14.9086` release URL returned HTTP 404, so the original workflow
  failed during installation and never reached conversion.

## What must pass

The smoke test creates a synthetic 6 by 4 metre CAD plan divided into two rooms,
encodes it as a real DWG, decodes it through the deployed worker and adapter, and checks
that the geometry engine recovers two 12 m² rooms with less than 1% area error.
Processing must use native CAD geometry, produce no CNN candidates, and leave
scale confirmation and room review pending. No customer drawings are used.

Adapter regression tests cover converter paths, source provenance, and rejected
or failed conversions. Original DWG and converted DXF fingerprints are recorded
separately. The HTTP tests send a generated DWG through the multipart upload
endpoint, verify CORS and preserved room measurements, and check malformed files,
missing converters, process-group cancellation, and request-directory cleanup.

`render-build.sh` installs the converter and runs both DXF and DWG worker smoke
tests before deployment. Worker CPU and file limits, the 45-second converter
timeout, and the 85-second request timeout apply to DWG processing. Conversion
temporary files stay inside the request directory, and cancellation terminates
the worker process group before removing that directory.

A passing synthetic round trip establishes this conversion path and its guards.
It does not establish compatibility with every DWG version, drafting convention,
external reference, or proprietary object, or validate PDF/image processing.
