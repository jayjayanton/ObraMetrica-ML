"""Experimental inference. Output coordinates are original-image pixels (not metres)."""
import json
from pathlib import Path
import cv2,numpy as np,torch
from PIL import Image,ImageOps
from shapely.geometry import shape,Polygon
from rasterio.features import shapes
from affine import Affine
from .models import UNet
from .schema import CLASSES,SPANISH,FEATURES,geometry_features,polygons,class_id,IGNORE

def letterbox(img,size):
    img=ImageOps.grayscale(img);w,h=img.size;ratio=min(size/w,size/h);nw,nh=max(1,round(w*ratio)),max(1,round(h*ratio));left=(size-nw)//2;top=(size-nh)//2
    canvas=Image.new('L',(size,size),255);canvas.paste(img.resize((nw,nh),Image.Resampling.LANCZOS),(left,top));return np.asarray(canvas),Affine(w/nw,0,-left*w/nw,0,h/nh,-top*h/nh),(left,top,nw,nh)
class Engine:
    def __init__(self,models,device='cpu'):
        models=Path(models);ck=torch.load(models/'cnn.pt',map_location=device,weights_only=True)
        if tuple(ck['classes'])!=CLASSES:raise ValueError('Class schema mismatch')
        self.size=ck['size'];self.device=device;self.model=UNet(len(CLASSES),ck['base']).to(device);self.model.load_state_dict(ck['state']);self.model.eval();self.seen=set(ck['seen_classes']);self.xgb=None
        if (models/'xgb.json').exists():
            from xgboost import XGBClassifier
            self.xgb=XGBClassifier();self.xgb.load_model(models/'xgb.json');self.meta=json.loads((models/'xgb_meta.json').read_text())
            if tuple(self.meta['features'])!=FEATURES:raise ValueError('Feature schema mismatch')
    def classify_polygon(self,poly,metres_per_pixel):
        if not self.xgb or not metres_per_pixel:return None
        from shapely.affinity import scale
        import pandas as pd
        g=scale(poly,xfact=metres_per_pixel,yfact=metres_per_pixel,origin=(0,0));p=self.xgb.predict_proba(pd.DataFrame([geometry_features(g)],columns=FEATURES))[0];i=int(p.argmax());return {'class':CLASSES[self.meta['classes'][i]],'score':float(p[i])}
    @torch.no_grad()
    def analyze(self,img,metres_per_pixel=None,threshold=.65,labels=()):
        a,t,valid=letterbox(img,self.size);x=torch.tensor(a.copy(),device=self.device,dtype=torch.float32)[None,None]/255
        logits,edge=self.model(x);prob=logits.softmax(1)[0].cpu().numpy();pred=prob.argmax(0);boundary=edge.sigmoid()[0].cpu().numpy();pred[boundary>.6]=0
        left,top,w,h=valid;inside=np.zeros(pred.shape,bool);inside[top:top+h,left:left+w]=True;pred[~inside]=0
        result=[]
        for c in sorted(self.seen-{0}):
            mask=((pred==c)&(prob[c]>=threshold)).astype('uint8');n,components,stats,_=cv2.connectedComponentsWithStats(mask,connectivity=4)
            for j in range(1,n):
                if stats[j,cv2.CC_STAT_AREA]<30:continue
                part=(components==j);score=float(prob[c][part].mean())
                for geo,_ in shapes(part.astype('uint8'),mask=part,transform=t):
                    for p in polygons(shape(geo)):
                        p=p.simplify(1,preserve_topology=True)
                        if not p.is_valid or p.area<=0:continue
                        from shapely.geometry import Point
                        hits=[class_id(l['text']) for l in labels if p.covers(Point(l['x'],l['y'])) and class_id(l['text'])!=IGNORE]
                        label_class=CLASSES[hits[0]] if len(set(hits))==1 else None
                        aux=self.classify_polygon(p,metres_per_pixel)
                        conflict=bool((label_class and label_class!=CLASSES[c]) or (aux and aux['class']!=CLASSES[c]))
                        # Do not make an unvalidated fusion score or claim statistical confidence.
                        result.append({'id':f'r{len(result)}','name':SPANISH[CLASSES[c]],'class':CLASSES[c],'model_score':score,'label_evidence':label_class,'geometry_classifier':aux,'conflict':conflict,'points':[list(v) for v in list(p.exterior.coords)[:-1]],'holes':[[list(v) for v in ring.coords] for ring in p.interiors],'reviewed':False,'source':'Experimental CNN candidate','area_m2':p.area*metres_per_pixel**2 if metres_per_pixel else None})
        return {'width':img.width,'height':img.height,'rooms':result,'scale_confirmed':bool(metres_per_pixel),'warnings':['Experimental predictions, not verified dimensions. Confirm all boundaries, scale and classes. Scores are uncalibrated.','Boundary erosion may undercount areas; holes must be preserved. No regulatory certification.']}
