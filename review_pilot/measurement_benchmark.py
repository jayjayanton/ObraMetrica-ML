"""Class-independent measurement evaluation for ObraMétrica V2, on frozen Swiss holdout.
No training. Compare existing semantic extraction and a fixed geometry-first alternative.
"""
import csv, io, json, math, sqlite3, zipfile, hashlib, shutil
from pathlib import Path
from collections import Counter
import numpy as np
import pandas as pd
import torch
from scipy import ndimage
from scipy.optimize import linear_sum_assignment
from shapely import wkt
from shapely.geometry import shape, mapping
from shapely.ops import unary_union
from rasterio.features import shapes
from affine import Affine
from obraml.schema import CLASSES, IGNORE, class_id, split_site, polygons
from obraml.data import draw_raster, REQUIRED, MD5, digest
from obraml.models import UNet

METHODS = ('v2_class_aware', 'geometry_first')
MIN_PIXELS = 30
MATCH_IOU = .50


def group_key(r):
    return tuple(str(r[k]) for k in ('site','building','floor'))


def read_holdout(manifest):
    rows = [json.loads(line) for line in Path(manifest).read_text().splitlines() if line.strip()]
    keys = [group_key(r) for r in rows]
    if len(set(keys)) != len(keys):
        raise ValueError('Duplicate floor groups in manifest')
    for r in rows:
        if split_site(r['site']) != r['split']:
            raise ValueError('Manifest site split differs from frozen V2 split')
    groups = {s:{str(r['site']) for r in rows if r['split']==s} for s in ('train','val','test')}
    if any(not g for g in groups.values()) or any(groups[a]&groups[b] for a,b in [('train','val'),('train','test'),('val','test')]):
        raise ValueError('Missing or overlapping site partitions')
    return [r for r in rows if r['split']=='test']


def stage_holdout(archive, target, manifest, max_floors=None):
    """Scan the original ZIP once; retain only the exact held-out floors, on disk."""
    archive, target = Path(archive), Path(target)
    rows=read_holdout(manifest)
    if max_floors is not None: rows=rows[:int(max_floors)]
    wanted={group_key(r) for r in rows}
    fingerprint=hashlib.sha256(json.dumps(sorted(wanted)).encode()).hexdigest()
    marker=target.with_suffix('.json')
    if target.exists() and marker.exists():
        if json.loads(marker.read_text()) == {'md5':MD5,'groups':fingerprint}:
            return rows
    target.unlink(missing_ok=True); marker.unlink(missing_ok=True)
    if digest(archive)!=MD5: raise ValueError('Official Swiss archive checksum mismatch')
    target.parent.mkdir(parents=True,exist_ok=True)
    con=sqlite3.connect(target)
    try:
        con.execute('CREATE TABLE geom(site TEXT, building TEXT, floor TEXT, plan TEXT, usage TEXT, kind TEXT, subtype TEXT, wkt TEXT)')
        batch=[]; seen=set(); count=0
        with zipfile.ZipFile(archive) as z:
            names=[n for n in z.namelist() if Path(n).name=='geometries.csv']
            if len(names)!=1: raise ValueError('Expected exactly one geometries.csv')
            with io.TextIOWrapper(z.open(names[0]),encoding='utf-8-sig',newline='') as f:
                rd=csv.DictReader(f)
                if not set(REQUIRED)<=set(rd.fieldnames or []): raise ValueError('Unexpected Swiss schema')
                for i,r in enumerate(rd,1):
                    key=(r['site_id'],r['building_id'],r['floor_id'])
                    if key in wanted and r['entity_type'].lower() in ('area','separator','opening','feature'):
                        batch.append(tuple(r[k] for k in REQUIRED)); seen.add(key); count+=1
                    if len(batch)>=10000:
                        con.executemany('INSERT INTO geom VALUES (?,?,?,?,?,?,?,?)',batch);batch.clear()
                    if i%1000000==0: print(f'Scanned {i:,} source rows; retained {count:,}',flush=True)
        con.executemany('INSERT INTO geom VALUES (?,?,?,?,?,?,?,?)',batch)
        con.execute('CREATE INDEX floor_idx ON geom(site,building,floor)');con.commit()
        if wanted-seen: raise ValueError(f'{len(wanted-seen)} manifest floors not found')
        marker.write_text(json.dumps({'md5':MD5,'groups':fingerprint}))
    except Exception:
        con.close();target.unlink(missing_ok=True);marker.unlink(missing_ok=True);raise
    finally: con.close()
    print(f'Staged {count:,} geometry records for {len(rows)} test floors.')
    return rows


def load_floor(con,row,size):
    """Reconstruct the same physical-input raster and exact metric reference geometries.
    Labels are used only for reference/scope, never to create predictions.
    """
    items=[];refs=[];ignored=[];audit=Counter()
    for plan,usage,kind,subtype,raw in con.execute('SELECT plan,usage,kind,subtype,wkt FROM geom WHERE site=? AND building=? AND floor=? ORDER BY rowid',group_key(row)):
        try:
            g=wkt.loads(raw)
            if g.is_empty or not np.isfinite(g.bounds).all(): continue
        except Exception: audit['bad_wkt']+=1;continue
        if kind.lower()=='area':
            residential=usage.upper()=='RESIDENTIAL'
            c=class_id(subtype) if residential else IGNORE
            for p in polygons(g):
                if c==IGNORE:
                    ignored.append(p);audit['nonresidential' if not residential else 'unmapped_residential']+=1
                else: refs.append((p,CLASSES[c]))
        else: items.append((kind.lower(),subtype,g))
    if not refs or not items: raise ValueError('Original manifest floor has no evaluable rooms or physical entities')
    t=Affine(*row['transform']); res=abs(t.a)
    if not (math.isfinite(res) and res>0 and abs(t.e+res)<1e-9 and abs(t.b)<1e-9 and abs(t.d)<1e-9 and math.isclose(res,row['metres_per_pixel'],rel_tol=1e-8)):
        raise ValueError('Unexpected manifest transform')
    image=draw_raster(items,t,size)
    return image, t, refs, ignored, dict(audit)


def component_polygons(labels,t):
    out=[]
    for geo,v in shapes(labels.astype(np.int32), mask=labels>0, transform=t, connectivity=4):
        for p in polygons(shape(geo)):
            p=p.simplify(abs(t.a),preserve_topology=True)
            if p.is_valid and p.area>0:out.append(p)
    return out


def labels_for_mask(mask):
    labs,n=ndimage.label(mask,structure=ndimage.generate_binary_structure(2,1))
    counts=np.bincount(labs.ravel()); keep=counts>=MIN_PIXELS;keep[0]=False
    labs[~keep[labs]]=0
    return labs


def extract(prob,boundary,t,seen):
    """Fixed extractors; no fitting or threshold selection on the test set."""
    semantic=prob.argmax(0);sem=semantic.copy();sem[boundary>.60]=0
    baseline=[]
    for c in sorted(set(seen)-{0}):
        labs=labels_for_mask((sem==c)&(prob[c]>=.65))
        baseline.extend(component_polygons(labs,t))
    # All seen room categories together. Boundary head splits adjacent rooms,
    # not the room's predicted semantic class. Recover only up to 2 eroded pixels
    # within predicted foreground from the nearest surviving core.
    foreground=prob[[c for c in sorted(set(seen)-{0})]].sum(0)>=.50
    cores=labels_for_mask(foreground & (boundary<=.60))
    if cores.max()>0:
        dist,idx=ndimage.distance_transform_edt(cores==0,return_indices=True)
        fill=(cores==0)&foreground&(dist<=2.)
        cores[fill]=cores[tuple(idx[:,fill])]
    return {'v2_class_aware':baseline,'geometry_first':component_polygons(cores,t)}


def iou_matrix(ref,pred):
    result=np.zeros((len(ref),len(pred)),dtype=float); intersects=np.zeros_like(result)
    for i,a in enumerate(ref):
        for j,b in enumerate(pred):
            if not a.intersects(b): continue
            inter=a.intersection(b).area
            intersects[i,j]=inter
            if inter>0:result[i,j]=inter/(a.area+b.area-inter)
    return result,intersects


def match(iou,threshold=MATCH_IOU):
    if not iou.size:return []
    eligible=iou>=threshold
    # Maximize number of eligible matches first, then IoU. Never accept low-IoU pairs.
    cost=-eligible.astype(float)*(min(iou.shape)+1+iou)
    a,b=linear_sum_assignment(cost)
    return [(int(i),int(j)) for i,j in zip(a,b) if eligible[i,j]]


def evaluate_floor(refs,pred,ignored,meta,method):
    reference=[g for g,c in refs]; ref_union=unary_union(reference); ignored_union=unary_union(ignored).difference(ref_union)
    # Ignore only candidates predominantly in explicitly unscored regions with
    # negligible known-room overlap. Record excluded candidates separately.
    scoped=[];excluded=0
    for p in pred:
        if p.area>0 and p.intersection(ignored_union).area/p.area>=.5 and p.intersection(ref_union).area/p.area<.1:
            excluded+=1
        else:scoped.append(p)
    ious,inter=iou_matrix(reference,scoped);pairs=match(ious);found={i:j for i,j in pairs};used=set(found.values());details=[]
    ra=np.array([g.area for g in reference]);pa=np.array([g.area for g in scoped]);
    for i,(r,category) in enumerate(refs):
        j=found.get(i);p=scoped[j] if j is not None else None
        d={**meta,'method':method,'status':'matched' if p is not None else 'missed','reference_id':i,'predicted_id':j,'reference_class':category,'reference_area_m2':r.area,'reference_perimeter_m':r.length,'predicted_area_m2':p.area if p is not None else None,'predicted_perimeter_m':p.length if p is not None else None,'iou':float(ious[i,j]) if p is not None else None}
        if p is not None:d.update(area_signed_error_m2=p.area-r.area,area_abs_error_m2=abs(p.area-r.area),area_relative_abs_pct=100*abs(p.area-r.area)/r.area,perimeter_abs_error_m=abs(p.length-r.length),perimeter_signed_error_m=p.length-r.length)
        details.append(d)
    for j,p in enumerate(scoped):
        if j not in used:details.append({**meta,'method':method,'status':'false_positive','predicted_id':j,'predicted_area_m2':p.area,'predicted_perimeter_m':p.length})
    # Split: two or more predictions each cover >=20% of the reference; merge:
    # two or more references each covered >=20% by the same prediction.
    overlaps=inter/ra[:,None] if len(reference) and len(scoped) else np.zeros_like(inter)
    split=int((np.sum(overlaps>=.2,axis=1)>=2).sum());merge=int((np.sum(overlaps>=.2,axis=0)>=2).sum())
    total_ref=ref_union.area; total_pred=unary_union(scoped).area
    floor={**meta,'method':method,'reference_rooms':len(refs),'predictions_scored':len(scoped),'predictions_ignored':excluded,'matched':len(pairs),'missed':len(refs)-len(pairs),'false_positive':len(scoped)-len(pairs),'possible_splits':split,'possible_merges':merge,'reference_union_area_m2':total_ref,'predicted_union_area_m2':total_pred,'floor_signed_error_m2':total_pred-total_ref,'floor_abs_error_m2':abs(total_pred-total_ref),'floor_abs_relative_pct':100*abs(total_pred-total_ref)/total_ref,'reference_overlap_m2':max(0,float(ra.sum()-total_ref)),'predicted_overlap_m2':max(0,float(pa.sum()-total_pred))}
    return floor,details,scoped


def summarize(floors,rooms):
    out={}
    for method,f in floors.groupby('method'):
        r=rooms[(rooms.method==method)&(rooms.status=='matched')]
        tp=int(f.matched.sum());nr=int(f.reference_rooms.sum());npred=int(f.predictions_scored.sum());
        precision=tp/npred if npred else 0.;recall=tp/nr if nr else 0.
        s={'floors':len(f),'reference_rooms':nr,'scored_predictions':npred,'ignored_predictions':int(f.predictions_ignored.sum()),'detection_precision_iou50':precision,'detection_recall_iou50':recall,'detection_f1_iou50':2*precision*recall/(precision+recall) if precision+recall else 0.,'matched_rooms':tp,'missed_rooms':int(f.missed.sum()),'false_positive_rooms':int(f.false_positive.sum()),'possible_splits':int(f.possible_splits.sum()),'possible_merges':int(f.possible_merges.sum()),'mean_floor_absolute_error_m2':float(f.floor_abs_error_m2.mean()),'mean_floor_absolute_relative_pct':float(f.floor_abs_relative_pct.mean()),'aggregate_area_bias_pct':100*float(f.floor_signed_error_m2.sum()/f.reference_union_area_m2.sum()),'reference_overlap_m2':float(f.reference_overlap_m2.sum())}
        for name,col,fn in [('mean_matched_iou','iou','mean'),('matched_area_mae_m2','area_abs_error_m2','mean'),('matched_area_bias_m2','area_signed_error_m2','mean'),('matched_area_median_abs_pct','area_relative_abs_pct','median'),('matched_perimeter_mae_m','perimeter_abs_error_m','mean')]:
            s[name]=float(getattr(r[col],fn)()) if len(r) else None
        s['matched_rooms_within_5pct_area']=float((r.area_relative_abs_pct<=5+1e-9).mean()) if len(r) else None
        s['matched_area_p90_abs_pct']=float(r.area_relative_abs_pct.quantile(.9)) if len(r) else None
        s['all_reference_rooms_detected_within_5pct_area']=int((r.area_relative_abs_pct<=5+1e-9).sum())/nr if len(r) else 0.
        out[method]=s
    return out


def load_checkpoint(path,device):
    ck=torch.load(path,map_location=device,weights_only=True)
    if tuple(ck['classes'])!=CLASSES:raise ValueError('Checkpoint schema mismatch')
    model=UNet(len(CLASSES),ck['base']).to(device);model.load_state_dict(ck['state']);model.eval()
    return model,int(ck['size']),set(ck['seen_classes'])


def overlay(image,t,refs,preds,path):
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    fig,axes=plt.subplots(1,2,figsize=(12,6)); inv=~t
    def draw(ax,p,c,style):
        for ring in [p.exterior,*p.interiors]:
            a=np.array([inv*(x,y) for x,y in ring.coords]);ax.plot(a[:,0]-.5,a[:,1]-.5,color=c,ls=style,lw=.8)
    for ax,(name,pp) in zip(axes,preds.items()):
        ax.imshow(image,cmap='gray',vmin=0,vmax=255)
        for p,c in refs:draw(ax,p,'#26865e','-')
        for p in pp:draw(ax,p,'#d46236','--')
        ax.set_title(name);ax.axis('off');ax.legend(handles=[Line2D([0],[0],color='#26865e',label='Reference'),Line2D([0],[0],color='#d46236',ls='--',label='Predicted')],loc='lower right',fontsize=8)
    fig.tight_layout();fig.savefig(path,dpi=150,bbox_inches='tight');plt.close(fig)


def run(db,rows,weights,out,device='cpu',batch=4):
    """Save each floor to disk atomically so an interrupted Colab session can resume."""
    out=Path(out);out.mkdir(parents=True,exist_ok=True); progress=out/'floors';progress.mkdir(exist_ok=True)
    model,size,seen=load_checkpoint(weights,device);config={'checkpoint_sha256':hashlib.sha256(Path(weights).read_bytes()).hexdigest(),'manifest_groups_sha256':hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest(),'methods':METHODS,'min_pixels':MIN_PIXELS,'match_iou':MATCH_IOU,'size':size,'scope':'Frozen Swiss V2 test set; original raster representations, known residential room polygons; no Ecuador validation','extractor_revision':'measurement-v1'}
    marker=out/'config.json'; encoded=json.dumps(config,sort_keys=True)
    if marker.exists() and json.dumps(json.loads(marker.read_text()),sort_keys=True)!=encoded:raise ValueError('Output directory contains a different experiment')
    marker.write_text(encoded)
    con=sqlite3.connect(db);all_f=[];all_r=[]
    try:
        for offset in range(0,len(rows),batch):
            pending=[]
            for i,row in enumerate(rows[offset:offset+batch],offset):
                sid=Path(row['file']).stem;done=progress/(sid+'.json')
                if done.exists():
                    result=json.loads(done.read_text());all_f.extend(result['floors']);all_r.extend(result['rooms']);continue
                image,t,refs,ignored,audit=load_floor(con,row,size)
                pending.append((i,row,sid,done,image,t,refs,ignored,audit))
            if not pending:continue
            x=torch.from_numpy(np.stack([p[4] for p in pending])).float().to(device)[:,None]/255
            with torch.inference_mode(): logits,edge=model(x);probs=logits.softmax(1).cpu().numpy();edges=edge.sigmoid().cpu().numpy()
            for k,(i,row,sid,done,image,t,refs,ignored,audit) in enumerate(pending):
                preds=extract(probs[k],edges[k],t,seen);fs=[];rs=[];scoped={}
                meta={'sample':sid,'site':row['site'],'building':row['building'],'floor':row['floor'],'metres_per_pixel':row['metres_per_pixel'],'unmapped_residential':audit.get('unmapped_residential',0),'nonresidential':audit.get('nonresidential',0),'bad_wkt':audit.get('bad_wkt',0)}
                for method,pp in preds.items():
                    f,r,p=evaluate_floor(refs,pp,ignored,meta,method);fs.append(f);rs.extend(r);scoped[method]=p
                if i<3:overlay(image,t,refs,scoped,out/f'overlay_{i+1}.png')
                temp=done.with_suffix('.tmp');temp.write_text(json.dumps({'floors':fs,'rooms':rs},allow_nan=False));temp.replace(done);all_f.extend(fs);all_r.extend(rs)
            print(f'Processed/resumed {min(offset+batch,len(rows))}/{len(rows)} floors',flush=True)
    finally:con.close()
    floors=pd.DataFrame(all_f);rooms=pd.DataFrame(all_r)
    for col in ['iou','area_abs_error_m2','area_signed_error_m2','area_relative_abs_pct','perimeter_abs_error_m']:
        if col not in rooms:rooms[col]=np.nan
    floors.to_csv(out/'floor_metrics.csv',index=False);rooms.to_csv(out/'room_metrics.csv',index=False)
    by_class=[]
    for (method,category),rr in rooms[rooms.status!='false_positive'].groupby(['method','reference_class']):
        matched=rr[rr.status=='matched'];by_class.append({'method':method,'reference_class':category,'reference_rooms':len(rr),'matched_rooms':len(matched),'detection_recall':len(matched)/len(rr),'matched_area_mae_m2':matched.area_abs_error_m2.mean(),'matched_median_absolute_relative_pct':matched.area_relative_abs_pct.median(),'matched_perimeter_mae_m':matched.perimeter_abs_error_m.mean()})
    pd.DataFrame(by_class).to_csv(out/'metrics_by_room_type.csv',index=False)
    report=summarize(floors,rooms);(out/'summary.json').write_text(json.dumps(report,indent=2,allow_nan=False))
    return report
