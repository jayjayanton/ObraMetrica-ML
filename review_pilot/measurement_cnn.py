"""Geometry-first CNN fine-tuning; Swiss Dwellings v3.0.0 (CC BY 4.0).
Retain V2 checkpoint separately; never use the geometry-only logits as room names.
Exact fixed V2 validation/test polygons; extra floors only from training sites.
"""
import hashlib,json,math,random,sqlite3
from collections import Counter
from pathlib import Path
import numpy as np
import pandas as pd
import torch
from torch.utils.data import Dataset,DataLoader
import torch.nn.functional as F
from shapely import wkt
from shapely.geometry import mapping
from affine import Affine
from rasterio.features import rasterize
from obraml.schema import CLASSES,IGNORE,class_id,split_site,polygons
from obraml.data import draw_raster
from obraml.models import UNet
from measurement_benchmark import (group_key,read_holdout,load_floor,load_checkpoint,
    extract,evaluate_floor,summarize,component_polygons,labels_for_mask)
from scipy import ndimage

REVISION='geometry-cnn-v1'
METHODS=('v2_class_aware','v2_geometry_first','measurement_cnn')
SEED=42

def atomic_json(path,obj):
    path=Path(path); tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(obj,indent=2,allow_nan=False));tmp.replace(path)

def atomic_torch(path,obj):
    path=Path(path);tmp=path.with_suffix(path.suffix+'.tmp');torch.save(obj,tmp);tmp.replace(path)

def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def rank(key):return hashlib.sha256(('geometry-cnn-v1:'+json.dumps(key)).encode()).hexdigest()

def fixed_rows(manifest):
    read_holdout(manifest) # validates site partitions and unique groups
    rows=[json.loads(x) for x in Path(manifest).read_text().splitlines() if x.strip()]
    return {s:[r for r in rows if r['split']==s] for s in ('train','val','test')}

def candidate_rows(db,manifest,max_train=3500):
    rows=fixed_rows(manifest);old=rows['train'];held={group_key(r) for r in rows['val']+rows['test']}
    oldkeys={group_key(r) for r in old}
    if max_train<len(old):raise ValueError('Training limit must retain all original training floors')
    with sqlite3.connect(db) as con:
        groups=con.execute("SELECT DISTINCT site,building,floor FROM geom WHERE lower(kind)='area' AND upper(usage)='RESIDENTIAL'")
        extra=[tuple(map(str,k)) for k in groups if split_site(k[0])=='train' and tuple(map(str,k)) not in oldkeys|held]
    extra=sorted(extra,key=rank)[:max_train-len(old)]
    new=[{'site':a,'building':b,'floor':c,'split':'train','file':hashlib.sha256(f'{a}/{b}/{c}'.encode()).hexdigest()[:20]+'.npz'} for a,b,c in extra]
    train=old+new
    assert all(split_site(r['site'])=='train' for r in train)
    assert not ({str(r['site']) for r in train}&{str(r['site']) for r in rows['val']+rows['test']})
    return train,rows['val'],rows['test']

def read_extra_floor(con,row,size):
    """New training examples use drawing-derived bounds only. Unknown spaces are ignored,
    not negatives. Preserve V2 reference taxonomy for fair measurement comparison."""
    items=[];refs=[];ignored=[];audit=Counter()
    for plan,usage,kind,subtype,raw in con.execute('SELECT plan,usage,kind,subtype,wkt FROM geom WHERE site=? AND building=? AND floor=? ORDER BY rowid',group_key(row)):
        try:
            g=wkt.loads(raw)
            if g.is_empty or not np.isfinite(g.bounds).all():continue
        except Exception:audit['bad_wkt']+=1;continue
        if kind.lower()=='area':
            residential=usage.upper()=='RESIDENTIAL';c=class_id(subtype) if residential else IGNORE
            for p in polygons(g):
                if c==IGNORE:
                    ignored.append(p);audit['unmapped_residential' if residential else 'nonresidential']+=1
                else:refs.append((p,CLASSES[c]))
        else:items.append((kind.lower(),subtype,g))
    if not refs or not items:return None,'no_rooms_or_linework'
    bounds=np.array([g.bounds for _,_,g in items]);lo=bounds[:,:2].min(0);hi=bounds[:,2:].max(0)
    side=float(max(hi-lo)*1.08);center=(lo+hi)/2
    if not math.isfinite(side) or side<=0:return None,'invalid_extent'
    res=side/size
    if res>.15:return None,'coarse_floor'
    xmin,ymin=center-side/2;xmax,ymax=center+side/2
    if any(p.bounds[0]<xmin or p.bounds[1]<ymin or p.bounds[2]>xmax or p.bounds[3]>ymax for p,_ in refs):return None,'reference_outside_drawing'
    t=Affine(res,0,xmin,0,-res,ymax)
    image=draw_raster(items,t,size)
    if np.all(image==255):return None,'empty_drawing'
    return (image,t,refs,ignored,dict(audit)),None

def targets(refs,ignored,t,size):
    # Room identities are not encoded in the input or binary target.
    mask=rasterize([(mapping(p),1) for p,_ in refs]+[(mapping(p),IGNORE) for p in ignored],out_shape=(size,size),transform=t,fill=0,dtype='uint8')
    border=rasterize([(mapping(p.boundary),1) for p,_ in refs],out_shape=(size,size),transform=t,fill=0,dtype='uint8',all_touched=True)
    return mask,border

def prepare_training(db,train,out,size,manifest_hash):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    config={'revision':REVISION,'size':size,'manifest_sha256':manifest_hash,'candidates_sha256':hashlib.sha256(json.dumps(train,sort_keys=True).encode()).hexdigest()}
    marker=out/'config.json'; index=out/'train_rows.json'; report=out/'prep_report.json'
    if marker.exists() and json.loads(marker.read_text())!=config:raise ValueError('Different local preparation configuration; choose a new directory')
    if index.exists() and report.exists() and marker.exists():
        rows=json.loads(index.read_text())
        if all((out/r['file']).is_file() for r in rows):return rows,json.loads(report.read_text())
    atomic_json(marker,config);rows=[];counts=Counter()
    con=sqlite3.connect(db)
    try:
        for i,row in enumerate(train,1):
            p=out/row['file']
            if p.exists():
                try:
                    with np.load(p,allow_pickle=False) as z:
                        if z['image'].shape!=(size,size) or z['mask'].shape!=(size,size) or z['border'].shape!=(size,size):raise ValueError('shape')
                    rows.append(row);counts['reused']+=1;counts['retained']+=1;continue
                except Exception:p.unlink(missing_ok=True)
            if 'transform' in row:
                image,t,refs,ignored,audit=load_floor(con,row,size)
            else:
                data,reason=read_extra_floor(con,row,size)
                if data is None:counts[reason]+=1;continue
                image,t,refs,ignored,audit=data
            y,b=targets(refs,ignored,t,size)
            if not (y==1).any():counts['no_valid_pixels']+=1;continue
            temp=p.with_suffix('.tmp')
            with open(temp,'wb') as f:np.savez_compressed(f,image=image,mask=y,border=b)
            temp.replace(p);rows.append(row);counts['retained']+=1
            if i%100==0:print(f'Prepared {i}/{len(train)} candidates ({len(rows)} retained)',flush=True)
    finally:con.close()
    if not rows:raise ValueError('No usable training floors')
    counts['candidates']=len(train);counts['training_sites']=len({r['site'] for r in rows})
    atomic_json(index,rows);atomic_json(report,dict(counts));return rows,dict(counts)

class GeometryDataset(Dataset):
    def __init__(self,root,rows):self.root=Path(root);self.rows=rows
    def __len__(self):return len(self.rows)
    def __getitem__(self,i):
        with np.load(self.root/self.rows[i]['file'],allow_pickle=False) as z:x,y,b=z['image'],z['mask'],z['border']
        k=random.randrange(4);x,y,b=(np.rot90(v,k) for v in (x,y,b))
        if random.random()<.5:x,y,b=(np.fliplr(v) for v in (x,y,b))
        x=np.clip(x.astype(np.float32)*random.uniform(.85,1.12)+random.uniform(-12,12),0,255)
        return torch.from_numpy(np.ascontiguousarray(x))[None]/255,torch.from_numpy(np.ascontiguousarray(y)).long(),torch.from_numpy(np.ascontiguousarray(b)).float()

def build_model(weights,device):
    """New binary semantic head; initialize shared weights and boundary head exactly from V2.
    Approximate initialization for new head using the old foreground weights and log-sum biases.
    """
    ck=torch.load(weights,map_location='cpu',weights_only=True)
    if tuple(ck['classes'])!=CLASSES:raise ValueError('V2 checkpoint schema mismatch')
    base=int(ck['base']);model=UNet(2,base)
    shared={k:v for k,v in ck['state'].items() if not k.startswith('semantic.')}
    missing,unexpected=model.load_state_dict(shared,strict=False)
    if set(missing)!={'semantic.weight','semantic.bias'} or unexpected:raise ValueError('Unexpected checkpoint architecture')
    seen=sorted(set(int(c) for c in ck['seen_classes'])-{0})
    with torch.no_grad():
        sw,sb=ck['state']['semantic.weight'],ck['state']['semantic.bias']
        model.semantic.weight[0].copy_(sw[0]);model.semantic.bias[0].copy_(sb[0]);model.semantic.weight[1].copy_(sw[seen].mean(0));model.semantic.bias[1].copy_(torch.logsumexp(sb[seen],0))
    return model.to(device),int(ck['size']),base

def loss_fn(logits,edge,y,b):
    valid=y!=IGNORE;fg=(y==1).float();v=valid.float()
    if not valid.any():return None
    # foreground/background CE + foreground Dice; sparse boundary BCE + Dice.
    p=logits.float().softmax(1)[:,1];q=edge.float().sigmoid()
    def dice(a,t):
        num=2*(a*t*v).sum(dim=(1,2))+1
        den=((a+t)*v).sum(dim=(1,2))+1
        return (1-num/den).mean()
    ce=F.cross_entropy(logits.float(),y,ignore_index=IGNORE)
    be=F.binary_cross_entropy_with_logits(edge.float()[valid],b[valid],pos_weight=torch.tensor(5.,device=edge.device))
    # Small floor-level area consistency penalty. Does not substitute for instance evaluation.
    signed=((p-fg)*v).sum((1,2));ref=(fg*v).sum((1,2));area=(signed.abs()/ref.clamp_min(64)).mean()
    return ce+.5*dice(p,fg)+.4*be+.3*dice(q,b)+.05*area

def geometry_extract(foreground,boundary,t):
    # Identical extraction settings as V2 geometry-first benchmark.
    foreground=foreground>=.50;cores=labels_for_mask(foreground&(boundary<=.60))
    if cores.max()>0:
        dist,idx=ndimage.distance_transform_edt(cores==0,return_indices=True)
        fill=(cores==0)&foreground&(dist<=2.);cores[fill]=cores[tuple(idx[:,fill])]
    return component_polygons(cores,t)

def evaluate(db,rows,model,size,device,batch=4,baseline=False,seen=None,method='measurement_cnn',progress=None):
    model.eval();floors=[];rooms=[];con=sqlite3.connect(db)
    if progress is not None:progress=Path(progress);progress.mkdir(parents=True,exist_ok=True)
    try:
        for i in range(0,len(rows),batch):
            group=[]
            for row in rows[i:i+batch]:
                sid=Path(row['file']).stem;cached=progress/(sid+'.json') if progress is not None else None
                if cached is not None and cached.exists():
                    r=json.loads(cached.read_text());floors.extend(r['floors']);rooms.extend(r['rooms']);continue
                group.append((row,sid,cached,*load_floor(con,row,size)))
            if not group:continue
            x=torch.from_numpy(np.stack([g[3] for g in group])).float().to(device)[:,None]/255
            with torch.inference_mode():z,e=model(x);pr=z.softmax(1).cpu().numpy();ed=e.sigmoid().cpu().numpy()
            for j,(row,sid,cached,image,t,refs,ignored,audit) in enumerate(group):
                if baseline:
                    q=extract(pr[j],ed[j],t,seen);preds={'v2_class_aware':q['v2_class_aware'],'v2_geometry_first':q['geometry_first']}
                else:preds={method:geometry_extract(pr[j,1],ed[j],t)}
                meta={'sample':sid,'site':row['site'],'building':row['building'],'floor':row['floor'],'metres_per_pixel':row['metres_per_pixel']}
                ff=[];rr=[]
                for name,pp in preds.items():
                    f,r,_=evaluate_floor(refs,pp,ignored,meta,name);ff.append(f);rr.extend(r)
                floors.extend(ff);rooms.extend(rr)
                if cached is not None:atomic_json(cached,{'floors':ff,'rooms':rr})
            if progress is not None and (i+batch)%40==0:print(f'Evaluated {min(i+batch,len(rows))}/{len(rows)} floors',flush=True)
    finally:con.close()
    df=pd.DataFrame(floors);dr=pd.DataFrame(rooms)
    for c in ('iou','area_abs_error_m2','area_signed_error_m2','area_relative_abs_pct','perimeter_abs_error_m'):
        if c not in dr:dr[c]=np.nan
    report=summarize(df,dr)
    for name,s in report.items():
        subset=dr[(dr.method==name)&(dr.status=='matched')];good=int((subset.area_relative_abs_pct<=5+1e-9).sum());s['rooms_matched_within_5pct']=good
        denom=s['reference_rooms']+s['scored_predictions'];s['measurement_f1_5pct']=2*good/denom if denom else 0.
    return report,df,dr

def train_model(db,root,train,val,weights,out,epochs=15,batch=4,lr=3e-4,device='cuda',seed=SEED):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    random.seed(seed);np.random.seed(seed);torch.manual_seed(seed)
    if device=='cuda' and not torch.cuda.is_available():raise RuntimeError('GPU required for full training')
    model,size,base=build_model(weights,device);opt=torch.optim.AdamW(model.parameters(),lr=lr)
    history=[];best=-1.;start=0
    amp=device=='cuda';scaler=torch.amp.GradScaler('cuda',enabled=amp)
    config={'revision':REVISION,'initial_checkpoint_sha256':sha(weights),'epochs':epochs,'batch':batch,'lr':lr,'seed':seed,'size':size,'amp':amp,'train_sha256':hashlib.sha256(json.dumps(train,sort_keys=True).encode()).hexdigest(),'val_sha256':hashlib.sha256(json.dumps(val,sort_keys=True).encode()).hexdigest()}
    conf=out/'training_config.json';latest=out/'latest.pt';bestpath=out/'best_geometry.pt'
    if conf.exists() and json.loads(conf.read_text())!=config:raise ValueError('Resume configuration mismatch')
    atomic_json(conf,config)
    if latest.exists():
        ck=torch.load(latest,map_location=device,weights_only=True)
        if ck['config']!=config:raise ValueError('Checkpoint configuration mismatch')
        model.load_state_dict(ck['state']);opt.load_state_dict(ck['optimizer']);scaler.load_state_dict(ck['scaler']);history=ck['history'];start=int(ck['epoch']);best=float(ck['best'])
        if not bestpath.exists():raise ValueError('Missing best checkpoint; restore or choose a new run')
        print(f'Resuming after completed epoch {start}',flush=True)
    ds=GeometryDataset(root,train)
    for epoch in range(start,epochs):
        # Deterministic epoch-level resume; no promise of bitwise GPU determinism.
        random.seed(seed+epoch);np.random.seed(seed+epoch);torch.manual_seed(seed+epoch)
        loader=DataLoader(ds,batch_size=batch,shuffle=True,num_workers=0,pin_memory=device=='cuda',generator=torch.Generator().manual_seed(seed+epoch))
        model.train();losses=[]
        for step,(x,y,b) in enumerate(loader,1):
            x,y,b=(z.to(device,non_blocking=True) for z in (x,y,b));opt.zero_grad(set_to_none=True)
            with torch.autocast(device_type=device,enabled=amp):logits,edge=model(x)
            loss=loss_fn(logits,edge,y,b)
            if loss is None:continue
            if not torch.isfinite(loss):raise RuntimeError('Nonfinite training loss')
            scaler.scale(loss).backward();scaler.unscale_(opt);torch.nn.utils.clip_grad_norm_(model.parameters(),5.);scaler.step(opt);scaler.update();losses.append(float(loss.detach()))
            if step%100==0:print(f'Epoch {epoch+1}/{epochs}: batch {step}/{len(loader)}',flush=True)
        if not losses:raise RuntimeError('No valid training batches')
        rep,_,_=evaluate(db,val,model,size,device,batch);s=rep['measurement_cnn'];row={'epoch':epoch+1,'train_loss':float(np.mean(losses)),'validation':s};history.append(row)
        score=s['measurement_f1_5pct'];improved=score>best
        if improved:
            best=score;atomic_torch(bestpath,{'state':model.state_dict(),'base':base,'size':size,'classes':['background','room_interior'],'objective':'class-independent geometry','epoch':epoch+1,'validation_score':score,'initial_checkpoint_sha256':config['initial_checkpoint_sha256']})
        atomic_torch(latest,{'state':model.state_dict(),'optimizer':opt.state_dict(),'scaler':scaler.state_dict(),'epoch':epoch+1,'best':best,'history':history,'config':config});atomic_json(out/'history.json',history)
        print(json.dumps({'epoch':epoch+1,'train_loss':row['train_loss'],'validation_measurement_f1_5pct':score,'validation_area_mae_m2':s['matched_area_mae_m2'],'best':best},allow_nan=False),flush=True)
    return bestpath

def compare_test(db,test,old_weights,new_weights,out,device='cuda',batch=4):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    config={'revision':REVISION,'old_sha256':sha(old_weights),'new_sha256':sha(new_weights),'test_sha256':hashlib.sha256(json.dumps(test,sort_keys=True).encode()).hexdigest(),'scope':'Frozen V2 Swiss test floors, known residential room polygons; retrospective, not Ecuador validation'}
    path=out/'evaluation_config.json'
    if path.exists() and json.loads(path.read_text())!=config:raise ValueError('Evaluation configuration mismatch')
    atomic_json(path,config)
    old,size,seen=load_checkpoint(old_weights,device)
    _,f0,r0=evaluate(db,test,old,size,device,batch,baseline=True,seen=seen,progress=out/'baseline_floors');del old
    ck=torch.load(new_weights,map_location=device,weights_only=True);assert ck['size']==size and ck['classes']==['background','room_interior'];new=UNet(2,ck['base']).to(device);new.load_state_dict(ck['state'])
    _,f1,r1=evaluate(db,test,new,size,device,batch,progress=out/'new_floors');f=pd.concat([f0,f1],ignore_index=True);r=pd.concat([r0,r1],ignore_index=True)
    report=summarize(f,r)
    for name,s in report.items():
        good=int(((r.method==name)&(r.status=='matched')&(r.area_relative_abs_pct<=5+1e-9)).sum());s['rooms_matched_within_5pct']=good;s['measurement_f1_5pct']=2*good/(s['reference_rooms']+s['scored_predictions'])
    f.to_csv(out/'floor_metrics.csv',index=False);r.to_csv(out/'room_metrics.csv',index=False);atomic_json(out/'summary.json',report)
    # Paired site-cluster bootstrap for the primary coverage metric and measurement F1.
    stat=[]
    for (site,method),q in f.groupby(['site','method']):
        good=int(((r.site==site)&(r.method==method)&(r.status=='matched')&(r.area_relative_abs_pct<=5+1e-9)).sum())
        stat.append({'site':site,'method':method,'good':good,'refs':int(q.reference_rooms.sum()),'pred':int(q.predictions_scored.sum())})
    wide=pd.DataFrame(stat).set_index(['site','method']);sites=sorted(f.site.unique());rng=np.random.default_rng(SEED);draws=rng.integers(0,len(sites),(1000,len(sites)));boot={}
    def metrics_for(m):
        a=wide.xs(m,level='method').loc[sites,['good','refs','pred']].to_numpy();b=a[draws].sum(1);return np.column_stack([b[:,0]/b[:,1],2*b[:,0]/(b[:,1]+b[:,2])])
    for m in ('v2_class_aware','v2_geometry_first'):
        d=metrics_for('measurement_cnn')-metrics_for(m)
        boot[m]={name:{'lower_95_pp':float(100*np.quantile(d[:,k],.025)),'upper_95_pp':float(100*np.quantile(d[:,k],.975))} for k,name in enumerate(['all_rooms_within_5pct_coverage','measurement_f1_5pct'])}
    atomic_json(out/'paired_site_bootstrap.json',boot)
    save_examples(db,test[:3],old_weights,new_weights,out,device)
    return report


def save_examples(db,rows,old_weights,new_weights,out,device):
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    out=Path(out);old,size,seen=load_checkpoint(old_weights,device)
    ck=torch.load(new_weights,map_location=device,weights_only=True);new=UNet(2,ck['base']).to(device);new.load_state_dict(ck['state']);new.eval()
    with sqlite3.connect(db) as con:
        for i,row in enumerate(rows,1):
            image,t,refs,ignored,audit=load_floor(con,row,size);x=torch.from_numpy(image.copy()).float().to(device)[None,None]/255
            with torch.inference_mode():
                a,b=old(x);preds=extract(a.softmax(1)[0].cpu().numpy(),b.sigmoid()[0].cpu().numpy(),t,seen);a,b=new(x);preds['measurement_cnn']=geometry_extract(a.softmax(1)[0,1].cpu().numpy(),b.sigmoid()[0].cpu().numpy(),t)
            fig,axs=plt.subplots(1,3,figsize=(15,5));inv=~t
            for ax,(name,pp) in zip(axs,preds.items()):
                ax.imshow(image,cmap='gray',vmin=0,vmax=255)
                for gs,col,style in [([g for g,_ in refs],'#26865e','-'),(pp,'#d46236','--')]:
                    for g in gs:
                        for ring in [g.exterior,*g.interiors]:
                            xy=np.asarray([inv*(u,v) for u,v in ring.coords]);ax.plot(xy[:,0]-.5,xy[:,1]-.5,c=col,ls=style,lw=.7)
                ax.set_title(name);ax.axis('off')
            axs[-1].legend(handles=[Line2D([0],[0],color='#26865e',label='Reference'),Line2D([0],[0],color='#d46236',ls='--',label='Prediction')],loc='lower right',fontsize=8)
            fig.tight_layout();fig.savefig(out/f'comparison_{i}.png',dpi=140,bbox_inches='tight');plt.close(fig)
