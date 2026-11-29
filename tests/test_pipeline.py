import csv,json,io
from pathlib import Path
import numpy as np,pytest
from shapely.geometry import box
from PIL import Image
from obraml.schema import split_site,class_id,CLASSES,IGNORE,geometry_features
from obraml.data import REQUIRED,stage,prepare
from obraml.train import load_manifest,train_cnn,train_xgb
from obraml.infer import Engine,letterbox
from obraml.importers import render_document
from obraml.adapter import to_project

def fixture_csv(path):
    sites={s:[] for s in ('train','val','test')}
    for i in range(1000):
        s=split_site(i)
        if len(sites[s])<3:sites[s].append(i)
        if all(len(v)==3 for v in sites.values()):break
    with open(path,'w',newline='') as f:
        wr=csv.writer(f);wr.writerow(REQUIRED)
        for i in sum(sites.values(),[]):
            for k,t,p in [('area','KITCHEN',box(0,0,3,3)),('area','LIVING_ROOM',box(3.15,0,8,3)),('area','BATHROOM',box(0,3.15,2,5)),('separator','WALL',box(3,0,3.15,3)),('separator','WALL',box(-.1,-.1,8.1,0)),('separator','WALL',box(-.1,3,8.1,3.15)),('feature','SINK',box(.2,.3,.8,1)),('feature','TOILET',box(.2,3.5,.7,4.2))]:wr.writerow([i,i,1,1,'RESIDENTIAL',k,t,p.wkt])

def test_label_and_geometry():
    assert CLASSES[class_id('Baño social')]=='bathroom'
    assert CLASSES[class_id('Dormitorio 2')]=='bedroom'
    assert CLASSES[class_id('ROOM')]=='room_unspecified'
    assert class_id('ARBITRARY')==IGNORE
    assert geometry_features(box(0,0,3,4))[:2]==[12,14]

def test_training_smoke(tmp_path):
    import torch;torch.set_num_threads(2)
    fixture_csv(tmp_path/'g.csv');assert stage(tmp_path/'g.csv',tmp_path/'g.sqlite')==72
    counts=prepare(tmp_path/'g.sqlite',tmp_path/'prepared',64);assert counts['rooms']==27
    rows=load_manifest(tmp_path/'prepared');assert len(rows)==9
    report=train_cnn(tmp_path/'prepared',tmp_path/'models',epochs=1,batch=2,base=4,device='cpu');assert 'mean_room_iou' in report['test']
    report=train_xgb(tmp_path/'prepared',tmp_path/'models',trees=5);assert 'macro_f1' in report
    engine=Engine(tmp_path/'models');img=Image.new('RGB',(90,60),'white');result=engine.analyze(img)
    assert result['width']==90 and not result['scale_confirmed'];assert all(r['area_m2'] is None and not r['reviewed'] for r in result['rooms'])

def test_pdf_and_dxf():
    import ezdxf
    stream=io.BytesIO();Image.new('RGB',(300,200),'white').save(stream,format='PDF',save_all=True,append_images=[Image.new('RGB',(200,300),'white')]);data=stream.getvalue();im,meta,_=render_document(data,'pdf',1);assert meta['page_count']==2 and im.height>im.width
    d=ezdxf.new();d.modelspace().add_line((0,0),(5,5));d.modelspace().add_text('COCINA',dxfattribs={'insert':(2,2),'height':.2});buf=io.StringIO();d.write(buf);im,meta,labels=render_document(buf.getvalue().encode(),'dxf');assert labels[0]['text']=='COCINA'

def test_adapter():
    r={'rooms':[{'id':'a','name':'Cocina','points':[[0,0],[1,0],[1,1]],'holes':[],'source':'test'},{'id':'b','name':'Sala','points':[],'holes':[[[0,0]]],'source':'test'}],'document':{'page':0},'image':'','width':10,'height':10,'warnings':[]}
    p=to_project(r);assert len(p['sheets'][0]['rooms'])==1 and not p['sheets'][0]['scaleConfirmed']

def test_api_refuses_unconfigured_or_unauthorized(monkeypatch,tmp_path):
    from fastapi.testclient import TestClient
    from obraml.api import app
    c=TestClient(app);file={'file':('test.png',b'not an image','image/png')}
    monkeypatch.delenv('OBRAML_API_TOKEN',raising=False)
    assert c.post('/v1/analyze',files=file).status_code==503
    monkeypatch.setenv('OBRAML_API_TOKEN','x'*48)
    assert c.post('/v1/analyze',files=file).status_code==401
    monkeypatch.setenv('OBRAML_MODELS',str(tmp_path/'no_models'))
    assert c.post('/v1/analyze',files=file,headers={'Authorization':'Bearer '+'x'*48}).status_code==503
