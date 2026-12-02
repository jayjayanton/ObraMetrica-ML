"""Regression: vector import must not invoke the neural inference runtime."""
import sys
from pathlib import Path
from unittest.mock import patch
import ezdxf
sys.path.insert(0,str(Path(__file__).resolve().parent))
from engine import analyze


def test_vector_import_without_model(tmp_path):
    doc=ezdxf.new()
    doc.units=6
    doc.layers.new('WALL')
    m=doc.modelspace()
    m.add_lwpolyline([(0,0),(6,0),(6,5),(0,5)],close=True,dxfattribs={'layer':'WALL'})
    path=tmp_path/'room.dxf'
    doc.saveas(path)
    with patch.dict(sys.modules,{'web_inference':None}):
        result=analyze(path,metres_per_unit=1.0)
    assert result['metadata']['processing_method']=='cad_geometry'
    assert result['metadata']['checkpoint_sha256'] is None
    assert result['comparison_candidates']['cnn']==[]
    assert all(r['source']!='cnn_unmatched' for r in result['rooms'])
