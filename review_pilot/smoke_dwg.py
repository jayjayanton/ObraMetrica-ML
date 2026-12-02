"""Exercise real LibreDWG encoding/decoding without customer plans."""
import os
import subprocess
import tempfile
from pathlib import Path
import ezdxf
from dwg_conversion import analyze_dwg

root = Path(__file__).resolve().parent.parent
encoder = root / ".cad/bin/dxf2dwg"
with tempfile.TemporaryDirectory() as tmp:
    d = Path(tmp)
    src = d / "two_rooms.dxf"
    dwg = d / "two_rooms.dwg"
    doc = ezdxf.new("R2000", units=6)
    doc.layers.new("A-WALL")
    m = doc.modelspace()
    m.add_lwpolyline([(0,0),(6,0),(6,4),(0,4)], close=True, dxfattribs={"layer":"A-WALL"})
    m.add_line((3,0),(3,4), dxfattribs={"layer":"A-WALL"})
    doc.saveas(src)
    subprocess.run([str(encoder), "-o", str(dwg), str(src)], timeout=45, check=True)
    assert dwg.read_bytes().startswith(b"AC10")
    p = analyze_dwg(dwg)
    faces = [r for r in p["rooms"] if r["source"] == "cad_face"]
    assert len(faces) == 2 and all(abs(r["area_m2"]-12)<0.12 for r in faces), faces
    assert p["metadata"]["source_format"] == "dwg"
    assert p["metadata"]["processing_method"] == "cad_geometry"
    assert p["comparison_candidates"]["cnn"] == []
    assert not p["scale_confirmed"]
    assert not any(r["reviewed"] for r in p["rooms"])
    print("DWG round trip passed: two 12 m² rooms; no CNN; scale and review required.")
