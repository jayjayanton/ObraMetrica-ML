"""Convert a user-supplied DWG locally using the pinned LibreDWG executable."""
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MAX_DWG = 8 * 1024 * 1024
MAX_DXF = 15 * 1024 * 1024


def cad_install_dir():
    """Use the same optional installation directory as the build script."""
    return Path(os.environ.get("OBRA_CAD_DIR") or ROOT.parent / ".cad").resolve()


def converter_path():
    return Path(os.environ.get("DWG_CONVERTER_PATH") or cad_install_dir() / "bin/dwg2dxf").resolve()


def converter_available():
    path = converter_path()
    return path.is_file() and os.access(path, os.X_OK)


def is_dwg_signature(data):
    return len(data) >= 6 and data[:4] == b"AC10" and data[4:6].isdigit()


def analyze_dwg(path, metres_per_unit=None, overrides=None):
    path = Path(path)
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_DWG:
        raise ValueError("DWG must contain data and be at most 8 MiB.")
    with path.open("rb") as stream:
        if not is_dwg_signature(stream.read(6)):
            raise ValueError("Invalid DWG signature.")
    converter = converter_path()
    if not converter.is_file() or not os.access(converter, os.X_OK):
        raise RuntimeError("DWG converter unavailable.")
    with tempfile.TemporaryDirectory(prefix="obra-dwg-") as tmp:
        directory = Path(tmp)
        source = directory / "input.dwg"
        target = directory / "output.dxf"
        source_data = path.read_bytes()
        source.write_bytes(source_data)
        try:
            subprocess.run([str(converter), "-o", str(target), str(source)],
                           cwd=directory, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=45, check=True)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            raise ValueError("DWG conversion did not complete successfully.") from exc
        if not target.is_file() or not 0 < target.stat().st_size <= MAX_DXF:
            raise ValueError("Converted DXF missing or exceeds size limit.")
        from engine import analyze
        result = analyze(target, metres_per_unit=metres_per_unit, overrides=overrides)
        result["metadata"].update(
            source=path.name,
            source_format="dwg",
            source_sha256=hashlib.sha256(source_data).hexdigest(),
            converted_format="dxf",
            converted_sha256=result["metadata"]["source_sha256"],
        )
        result["scale_confirmed"] = False
        return result
