"""Convert a user-supplied DWG locally using the pinned LibreDWG executable."""
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MAX_DWG = 8 * 1024 * 1024
MAX_DXF = 15 * 1024 * 1024

def analyze_dwg(path, metres_per_unit=None, overrides=None):
    from engine import analyze
    path = Path(path)
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_DWG:
        raise ValueError("DWG must contain data and be at most 8 MiB.")
    with path.open("rb") as stream:
        if stream.read(6)[:4] != b"AC10":
            raise ValueError("Invalid DWG signature.")
    converter = Path(os.environ.get("DWG_CONVERTER_PATH", str(ROOT.parent / ".cad/bin/dwg2dxf"))).resolve()
    if not converter.is_file() or not os.access(converter, os.X_OK):
        raise RuntimeError("DWG converter unavailable.")
    with tempfile.TemporaryDirectory(prefix="obra-dwg-") as tmp:
        directory = Path(tmp)
        source = directory / "input.dwg"
        target = directory / "output.dxf"
        source.write_bytes(path.read_bytes())
        try:
            subprocess.run([str(converter), "-o", str(target), str(source)],
                           cwd=directory, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=45, check=True)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            raise ValueError("DWG conversion did not complete successfully.") from exc
        if not target.is_file() or not 0 < target.stat().st_size <= MAX_DXF:
            raise ValueError("Converted DXF missing or exceeds size limit.")
        result = analyze(target, metres_per_unit=metres_per_unit, overrides=overrides)
        result["metadata"].update(source=path.name, source_format="dwg", converted_format="dxf")
        result["scale_confirmed"] = False
        return result
