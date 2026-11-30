"""Experimental CAD/CNN room candidate benchmark, not an automatic takeoff tool.
Supported DXF: one modelspace floor with explicit wall/door-threshold/fixture layers,
closed straight LWPOLYLINE area outlines in the XY plane. Reject unsupported shapes
in mapped layers. Room reference polygons must be supplied independently, never used
as inference features. DWG must first be converted locally to DXF.
"""
import argparse, json, math, hashlib
from pathlib import Path
import ezdxf, numpy as np, torch
from affine import Affine
from shapely.geometry import Polygon, box, mapping, shape
from shapely.ops import unary_union
from shapely.affinity import scale
from scipy.optimize import linear_sum_assignment
from obraml.models import UNet
from obraml.data import draw_raster
from obraml.schema import polygons
from measurement_cnn import geometry_extract
from measurement_benchmark import evaluate_floor, summarize, iou_matrix, match
import pandas as pd

UNITS={1:0.0254,2:0.3048,4:0.001,5:0.01,6:1.0}

def extract_dxf(path,wall_layers,door_layers,fixture_layers,metres_per_unit=None):
    doc=ezdxf.readfile(path)
    header_unit=int(doc.units)
    factor=metres_per_unit if metres_per_unit is not None else UNITS.get(header_unit)
    if factor is None or not math.isfinite(factor) or factor<=0: raise ValueError('Confirm drawing units explicitly; no supported unit code')
    layers={}
    for kind,values in [('separator',wall_layers),('opening',door_layers),('feature',fixture_layers)]:
        for v in values:
            if v.casefold() in layers: raise ValueError('Layer roles must be distinct')
            layers[v.casefold()]=kind
    items=[]; ignored={}; used={}
    for e in doc.modelspace():
        kind=layers.get(e.dxf.layer.casefold())
        if kind is None:
            ignored[e.dxf.layer]=ignored.get(e.dxf.layer,0)+1; continue
        if e.dxftype()!='LWPOLYLINE' or not e.closed or any(abs(v[4])>1e-12 or abs(v[2])>1e-12 or abs(v[3])>1e-12 for v in e.get_points('xyseb')): raise ValueError(f'Unsupported mapped entity: {e.dxftype()} on {e.dxf.layer}; use explicit closed straight footprints')
        if abs(e.dxf.elevation)>1e-8 or tuple(e.dxf.extrusion)!=(0.0,0.0,1.0):raise ValueError('Non-XY geometry is unsupported')
        p=Polygon([(x*factor,y*factor) for x,y in e.get_points('xy')]);
        if not p.is_valid or p.area<=0 or not np.isfinite(p.bounds).all():raise ValueError('Invalid mapped polygon')
        items.append((kind,e.dxf.layer,p));used[e.dxf.layer]=used.get(e.dxf.layer,0)+1
    if not any(k=='separator' for k,_,_ in items):raise ValueError('No mapped wall footprints')
    return items, {'declared_unit_code':header_unit,'metres_per_unit':factor,'unit_source':'user override' if metres_per_unit is not None else 'DXF header; verify independently','mapped_entity_counts':used,'unmapped_entity_counts':ignored}

def direct_candidates(items,min_area=.5):
    barrier=unary_union([p for k,_,p in items if k in ('separator','opening')]);x0,y0,x1,y1=barrier.bounds
    frame=box(x0-1,y0-1,x1+1,y1+1)
    return [p for p in polygons(frame.difference(barrier)) if not p.intersects(frame.boundary) and p.area>=min_area]

def predict(items,weights):
    ck=torch.load(weights,map_location='cpu',weights_only=True)
    if ck.get('objective')!='class-independent geometry' or len(ck['classes'])!=2:raise ValueError('Unexpected checkpoint')
    torch.set_num_threads(2)
    model=UNet(2,ck['base']);model.load_state_dict(ck['state']);model.eval();size=ck['size']
    bounds=np.array([p.bounds for _,_,p in items]);lo=bounds[:,:2].min(0);hi=bounds[:,2:].max(0);side=float(max(hi-lo)*1.08);cx,cy=(lo+hi)/2;res=side/size
    if res>.15:raise ValueError('Raster resolution outside model preparation limit; select smaller floor view')
    t=Affine(res,0,cx-side/2,0,-res,cy+side/2);im=draw_raster(items,t,size)
    with torch.inference_mode():
        logits,edge=model(torch.from_numpy(im.copy()).float()[None,None]/255.)
        result=geometry_extract(logits.softmax(1)[0,1].numpy(),edge.sigmoid()[0].numpy(),t)
    return result,im,t

def refine(cnn,cad,threshold=.65):
    iou,inter=iou_matrix(cnn,cad)
    # Require mutual unique candidate association, and reject many-to-one and one-to-many cases.
    matches={};review=[]
    if iou.size:
        for i,j in match(iou,threshold):
            pred_cover=inter[i,:]/cnn[i].area;cad_cover=inter[:,j]/cad[j].area
            if (pred_cover>=.15).sum()==1 and (cad_cover>=.15).sum()==1: matches[i]=j
    out=[]
    for i,p in enumerate(cnn):
        j=matches.get(i)
        out.append(cad[j] if j is not None else p)
        review.append({'id':i,'source':'cad_refined' if j is not None else 'cnn_unresolved','cad_iou':float(iou[i,j]) if j is not None else None,'reviewed':False})
    # Separate unmatched CAD suggestions; do not count them silently as verified rooms.
    return out,review,[j for j in range(len(cad)) if j not in set(matches.values())]

def run(dxf,weights,out,wall_layers,door_layers,fixture_layers,metres_per_unit=None,reference=None):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    items,info=extract_dxf(dxf,wall_layers,door_layers,fixture_layers,metres_per_unit)
    cad=direct_candidates(items);cnn,im,t=predict(items,weights);hybrid,review,unmatched=refine(cnn,cad)
    methods={'cad_only':cad,'cnn_only':cnn,'hybrid':hybrid};report={'source':Path(dxf).name,'source_sha256':hashlib.sha256(Path(dxf).read_bytes()).hexdigest(),'checkpoint_sha256':hashlib.sha256(Path(weights).read_bytes()).hexdigest(),'scope':'experimental candidate geometry, one floor, mapped closed straight footprint polylines only','units':info,'candidate_counts':{k:len(v) for k,v in methods.items()},'refined':sum(x['source']=='cad_refined' for x in review),'unmatched_cad_suggestions':unmatched,'warnings':['All polygons need human review, unit confirmation and independent dimension checks.','Door threshold convention must match intended floor area. Unmapped entities are ignored.','No DWG conversion, automatic layer mapping, curved/line-only walls, blocks, or multi-floor parsing in this prototype.']}
    for method,ps in methods.items():
        f=[]
        for i,p in enumerate(ps):
            meta={'method':method,'id':i,'area_m2_candidate':p.area,'perimeter_m_candidate':p.length,'reviewed':False}
            if method=='hybrid':meta.update(review[i])
            f.append({'type':'Feature','geometry':mapping(p),'properties':meta})
        (out/f'{method}.geojson').write_text(json.dumps({'type':'FeatureCollection','features':f},indent=2))
    refs=[]
    if reference:
        refs=[(shape(f['geometry']),f['properties'].get('name','room')) for f in json.loads(Path(reference).read_text())['features']]
        floors=[];rooms=[]
        for method,ps in methods.items():
            fl,r,_=evaluate_floor(refs,ps,[],{'floor':'demo'},method);floors.append(fl);rooms.extend(r)
        report['evaluation']=summarize(pd.DataFrame(floors),pd.DataFrame(rooms));pd.DataFrame(rooms).to_csv(out/'room_metrics.csv',index=False)
    (out/'report.json').write_text(json.dumps(report,indent=2,allow_nan=False))
    import matplotlib.pyplot as plt
    fig,axs=plt.subplots(1,3,figsize=(12,4),constrained_layout=True);inv=~t
    for ax,(name,ps) in zip(axs,methods.items()):
        ax.imshow(im,cmap='gray',vmin=0,vmax=255);ax.set_title(f'{name}: {len(ps)} candidates');ax.axis('off')
        for p in ps:
            for ring in [p.exterior,*p.interiors]:
                arr=np.array([inv*(x,y) for x,y in ring.coords]);ax.plot(arr[:,0]-.5,arr[:,1]-.5,color='#d95f02',lw=1.2)
        for p,_ in refs:
            arr=np.array([inv*(x,y) for x,y in p.exterior.coords]);ax.plot(arr[:,0]-.5,arr[:,1]-.5,color='#19845a',ls='--',lw=.9)
    fig.suptitle('Synthetic DXF integration test — green dashed reference, orange prediction' if reference else 'Unreviewed room candidates')
    fig.savefig(out/'comparison.png',dpi=150);plt.close(fig)
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('dxf');p.add_argument('weights');p.add_argument('out');p.add_argument('--walls',nargs='+',required=True);p.add_argument('--doors',nargs='*',default=[]);p.add_argument('--fixtures',nargs='*',default=[]);p.add_argument('--metres-per-unit',type=float);p.add_argument('--reference');a=p.parse_args();print(json.dumps(run(a.dxf,a.weights,a.out,a.walls,a.doors,a.fixtures,a.metres_per_unit,a.reference),indent=2))
