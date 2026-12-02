"""Exercise real LibreDWG encoding/decoding without customer plans."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import ezdxf
from dwg_conversion import cad_install_dir


def main():
    encoder = cad_install_dir() / "bin/dxf2dwg"
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        src = d / "two_rooms.dxf"
        dwg = d / "drawing.dwg"
        doc = ezdxf.new("R2000", units=6)
        doc.layers.new("A-WALL")
        m = doc.modelspace()
        m.add_lwpolyline([(0,0),(6,0),(6,4),(0,4)], close=True, dxfattribs={"layer":"A-WALL"})
        m.add_line((3,0),(3,4), dxfattribs={"layer":"A-WALL"})
        doc.saveas(src)
        subprocess.run([str(encoder), "-o", str(dwg), str(src)], timeout=45, check=True)
        source_data = dwg.read_bytes()
        assert source_data.startswith(b"AC10")
        (d / 'request.json').write_text(json.dumps({
            'mode':'analyze','filename':'two_rooms.dwg','source_format':'dwg',
            'factor':None,'roles':{},
        }))
        subprocess.run([sys.executable,str(Path(__file__).with_name('public_worker.py')),str(d)],
                       env=dict(os.environ,OBRA_PUBLIC='1',OPENBLAS_NUM_THREADS='1',
                                OMP_NUM_THREADS='1',TMPDIR=str(d)),timeout=85,check=True)
        response=json.loads((d / 'result.json').read_text())
        assert response['ok'],response
        p=response['result']
        faces = [r for r in p["rooms"] if r["source"] == "cad_face"]
        assert len(faces) == 2 and all(abs(r["area_m2"]-12)<0.12 for r in faces), faces
        assert p["metadata"]["source_format"] == "dwg"
        assert p["metadata"]["source"] == "two_rooms.dwg"
        assert p["metadata"]["source_sha256"] == hashlib.sha256(source_data).hexdigest()
        assert p["metadata"]["converted_format"] == "dxf"
        assert p["metadata"]["converted_sha256"] != p["metadata"]["source_sha256"]
        assert p["metadata"]["processing_method"] == "cad_geometry"
        assert p["comparison_candidates"]["cnn"] == []
        assert not p["scale_confirmed"]
        assert not any(r["reviewed"] for r in p["rooms"])
        areas = sorted(r["area_m2"] for r in faces)
        max_error_pct = max(abs(area - 12) / 12 * 100 for area in areas)
        print(
            f"DWG round trip passed ({source_data[:6].decode('ascii')}): "
            f"room areas {areas} m²; maximum area error {max_error_pct:.6f}%; "
            "no CNN; scale and review required."
        )


if __name__ == "__main__":
    main()
