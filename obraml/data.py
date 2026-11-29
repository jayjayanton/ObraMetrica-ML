"""Version-pinned download, streaming SQLite staging and leakage-safe raster preparation."""
import argparse,csv,hashlib,json,sqlite3,urllib.request,zipfile,io,shutil
from collections import Counter
from pathlib import Path
import numpy as np
from shapely import wkt
from shapely.geometry import box, mapping
from rasterio.features import rasterize
from affine import Affine
from .schema import CLASSES,IGNORE,FEATURES,class_id,split_site,geometry_features,polygons
URL='https://zenodo.org/records/7788422/files/swiss-dwellings-v3.0.0.zip?download=1'
MD5='3b7915ecd5bf8e492a3e78c598b74123'
REQUIRED=('site_id','building_id','floor_id','plan_id','unit_usage','entity_type','entity_subtype','geometry')
def digest(path):
    h=hashlib.md5()
    with open(path,'rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()
def download(dest):
    dest=Path(dest);dest.parent.mkdir(parents=True,exist_ok=True)
    if dest.exists() and digest(dest)==MD5:return
    tmp=dest.with_suffix('.part')
    with urllib.request.urlopen(URL,timeout=60) as r,open(tmp,'wb') as f:shutil.copyfileobj(r,f,1024*1024)
    if digest(tmp)!=MD5:raise ValueError('Official archive checksum mismatch')
    tmp.replace(dest)
def stage(source,db):
    """Disk-backed staging, not dependent on CSV sort order. No original drawings copied to Git."""
    source,db=Path(source),Path(db);db.parent.mkdir(parents=True,exist_ok=True)
    if db.exists():raise FileExistsError(f'{db}; delete explicitly to restage')
    archive=None;conn=sqlite3.connect(db)
    try:
        if source.suffix=='.zip':
            archive=zipfile.ZipFile(source);names=[n for n in archive.namelist() if Path(n).name=='geometries.csv']
            if len(names)!=1:raise ValueError('Expected exactly one geometries.csv')
            handle=io.TextIOWrapper(archive.open(names[0]),encoding='utf-8-sig',newline='')
        else:handle=open(source,encoding='utf-8-sig',newline='')
        with handle:
            rd=csv.DictReader(handle)
            if not set(REQUIRED)<=set(rd.fieldnames or []):raise ValueError(f'Missing columns: {set(REQUIRED)-set(rd.fieldnames or [])}')
            conn.execute('CREATE TABLE geom(site TEXT,building TEXT,floor TEXT,plan TEXT,usage TEXT,kind TEXT,subtype TEXT,wkt TEXT)')
            batch=[];n=0
            for row in rd:
                if not row['site_id'] or not row['building_id'] or not row['floor_id']:continue
                if row['entity_type'].lower() not in ('area','separator','opening','feature'):continue
                batch.append(tuple(row[k] for k in REQUIRED));n+=1
                if len(batch)>=10000:conn.executemany('INSERT INTO geom VALUES(?,?,?,?,?,?,?,?)',batch);batch.clear()
            conn.executemany('INSERT INTO geom VALUES(?,?,?,?,?,?,?,?)',batch)
            conn.execute('CREATE INDEX floor_idx ON geom(site,building,floor)');conn.commit()
            return n
    except Exception:
        conn.close();db.unlink(missing_ok=True);raise
    finally:
        conn.close()
        if archive:archive.close()
def draw_raster(items,transform,size):
    """Inputs use ONLY physical entities, never room polygons or target class values."""
    layers=[]
    for kind in ('separator','opening','feature'):
        geoms=[(mapping(g),1) for k,s,g in items if k==kind and not g.is_empty]
        layers.append(rasterize(geoms,out_shape=(size,size),transform=transform,fill=0,dtype='uint8',all_touched=True) if geoms else np.zeros((size,size),np.uint8))
    # Single channel approximates ordinary monochrome plans; no semantic target leaked into input.
    img=np.full((size,size),255,np.uint8)
    img[layers[0]>0]=25;img[layers[1]>0]=120;img[layers[2]>0]=65
    return img

def prepare(db,out,size=512,max_floors=None):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    if (out/'manifest.jsonl').exists():raise FileExistsError('Choose a fresh output directory')
    counts=Counter();unknown=Counter();conn=sqlite3.connect(db)
    groups=conn.execute('SELECT DISTINCT site,building,floor FROM geom ORDER BY site,building,floor')
    with open(out/'manifest.jsonl','w') as man,open(out/'features.csv','w',newline='') as ft:
        writer=csv.writer(ft);writer.writerow(['site','split','sample','target',*FEATURES])
        for i,(site,building,floor) in enumerate(groups):
            if max_floors is not None and i>=max_floors:break
            rows=conn.execute('SELECT plan,usage,kind,subtype,wkt FROM geom WHERE site=? AND building=? AND floor=?',(site,building,floor))
            items=[];rooms=[];ignored=[]
            for plan,usage,kind,subtype,geom in rows:
                try:g=wkt.loads(geom)
                except Exception:counts['bad_wkt']+=1;continue
                if g.is_empty or not np.isfinite(g.bounds).all():continue
                if kind.lower()=='area':
                    cid=class_id(subtype) if usage.upper()=='RESIDENTIAL' else IGNORE
                    for poly in polygons(g):
                        if cid==IGNORE:ignored.append(poly);unknown[subtype]+=1
                        else:rooms.append((poly,cid))
                else:items.append((kind.lower(),subtype,g))
            if not rooms or not items:counts['skipped_floor']+=1;continue
            bounds=np.array([g.bounds for g,c in rooms]+[g.bounds for g in ignored]+[g.bounds for _,_,g in items]);lo=bounds[:,:2].min(0);hi=bounds[:,2:].max(0)
            side=max(hi-lo)*1.08
            if not np.isfinite(side) or side<=0:continue
            # Entire floor kept together; use metric tiles in later high-res training if detail is lost.
            cx,cy=(lo+hi)/2;res=side/size;transform=Affine(res,0,cx-side/2,0,-res,cy+side/2)
            if res>.15:counts['coarse_floor']+=1;continue
            img=draw_raster(items,transform,size)
            if np.all(img==255):counts['empty_input']+=1;continue
            mask=rasterize([(mapping(g),c) for g,c in rooms]+[(mapping(g),IGNORE) for g in ignored],out_shape=(size,size),transform=transform,fill=0,dtype='uint8')
            # Explicit boundaries distinguish adjacent same-class rooms; no boundaries supplied to model inputs.
            border=rasterize([(mapping(g.boundary),1) for g,c in rooms],out_shape=(size,size),transform=transform,fill=0,dtype='uint8',all_touched=True)
            split=split_site(site);sid=hashlib.sha256(f'{site}/{building}/{floor}'.encode()).hexdigest()[:20];file=f'{sid}.npz'
            np.savez_compressed(out/file,image=img,mask=mask,border=border)
            man.write(json.dumps({'file':file,'site':site,'building':building,'floor':floor,'split':split,'metres_per_pixel':res,'transform':list(transform)[:6]})+'\n')
            for g,c in rooms:writer.writerow([site,split,sid,c,*geometry_features(g)])
            counts[split]+=1;counts['rooms']+=len(rooms)
    conn.close();(out/'preparation.json').write_text(json.dumps({'counts':counts,'unknown_subtypes':unknown,'classes':CLASSES,'features':FEATURES},indent=2))
    return counts

def main():
    p=argparse.ArgumentParser();s=p.add_subparsers(dest='cmd',required=True)
    d=s.add_parser('download');d.add_argument('dest');d=s.add_parser('stage');d.add_argument('source');d.add_argument('db')
    d=s.add_parser('prepare');d.add_argument('db');d.add_argument('out');d.add_argument('--size',type=int,default=512);d.add_argument('--max-floors',type=int)
    a=p.parse_args()
    if a.cmd=='download':download(a.dest)
    elif a.cmd=='stage':print(stage(a.source,a.db))
    else:print(prepare(a.db,a.out,a.size,a.max_floors))
if __name__=='__main__':main()
