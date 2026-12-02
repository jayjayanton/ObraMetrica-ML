"""Generate a public synthetic plan and exercise the deployed worker, not private drawings."""
import json,os,subprocess,sys,tempfile
from pathlib import Path
import ezdxf
from editor import apply_edit
ROOT=Path(__file__).resolve().parent
demo=ROOT/'static'/'demo_floor.dxf'
doc=ezdxf.new('R2010',units=6);m=doc.modelspace()
doc.layers.new('A-WALL')
m.add_lwpolyline([(0,0),(6,0),(6,4),(0,4)],close=True,dxfattribs={'layer':'A-WALL'})
m.add_line((3,0),(3,4),dxfattribs={'layer':'A-WALL'})
doc.saveas(demo)
with tempfile.TemporaryDirectory() as td:
    p=Path(td)
    (p/'drawing.dxf').write_bytes(demo.read_bytes())
    (p/'request.json').write_text(json.dumps({'mode':'analyze','filename':'demo_floor.dxf','factor':None,'roles':{}}))
    subprocess.run([sys.executable,str(ROOT/'public_worker.py'),td],env=dict(os.environ,OBRA_PUBLIC='1',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1'),timeout=85,check=True)
    result=json.loads((p/'result.json').read_text())
    assert result['ok'],result
    project=result['result']
    assert not any(x.startswith('CNN unavailable:') for x in project['warnings']),project['warnings']
    assert project['comparison_candidates']['cnn']==[], 'CAD import must not invoke CNN'
    assert project['metadata']['processing_method']=='cad_geometry'
    assert project['metadata']['checkpoint_sha256'] is None
    assert all(r['source']!='cnn_unmatched' for r in project['rooms'])
    faces=[r for r in project['rooms'] if r['source']=='cad_face']
    assert len(faces)==2 and all(abs(r['area_m2']-12)<1e-6 for r in faces),faces
    assert not project['scale_confirmed'] and not any(r['reviewed'] for r in project['rooms'])
    project,_=apply_edit(project,{'type':'confirm_scale','confirmed':True})
    project,_=apply_edit(project,{'type':'review','id':faces[0]['id'],'reviewed':True})
    assert any(r['reviewed'] for r in project['rooms'])
print('Runtime smoke passed: DXF worker, no CNN, two 12 m² CAD faces, scale confirmation and approval.',flush=True)
