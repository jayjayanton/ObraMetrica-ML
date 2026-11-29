"""Run CNN/XGBoost baselines and report held-out performance; no pretrained downloads."""
import argparse,json,random
from pathlib import Path
import numpy as np,pandas as pd,torch
from torch.utils.data import Dataset,DataLoader
import torch.nn.functional as F
from sklearn.metrics import classification_report, confusion_matrix, f1_score
from sklearn.preprocessing import LabelEncoder
from xgboost import XGBClassifier
from .schema import CLASSES,IGNORE,FEATURES
from .models import UNet

def seed_all(seed):
    random.seed(seed);np.random.seed(seed);torch.manual_seed(seed)
    if torch.cuda.is_available():torch.cuda.manual_seed_all(seed)
class PlanData(Dataset):
    def __init__(self,root,split,aug=False):
        self.root=Path(root);self.rows=[json.loads(x) for x in (self.root/'manifest.jsonl').read_text().splitlines()];self.rows=[x for x in self.rows if x['split']==split];self.aug=aug
    def __len__(self):return len(self.rows)
    def __getitem__(self,i):
        with np.load(self.root/self.rows[i]['file']) as z:
            x,y,b=z['image'],z['mask'],z['border']
        if self.aug:
            k=random.randrange(4);x,y,b=(np.rot90(v,k) for v in (x,y,b))
            if random.random()<.5:x,y,b=(np.fliplr(v) for v in (x,y,b))
            x=np.clip(x.astype(np.float32)*random.uniform(.8,1.15)+random.uniform(-15,15),0,255)
        return torch.tensor(np.ascontiguousarray(x),dtype=torch.float32)[None]/255,torch.tensor(np.ascontiguousarray(y),dtype=torch.long),torch.tensor(np.ascontiguousarray(b),dtype=torch.float32)
def load_manifest(root):
    rows=[json.loads(x) for x in (Path(root)/'manifest.jsonl').read_text().splitlines()];groups={s:{r['site'] for r in rows if r['split']==s} for s in ('train','val','test')}
    if any(not g for g in groups.values()) or any(groups[a]&groups[b] for a,b in (('train','val'),('train','test'),('val','test'))):raise ValueError('Need nonempty, site-disjoint train, val and test sets')
    return rows

def metrics(cm):
    tp=cm.diagonal();den=cm.sum(0)+cm.sum(1)-tp
    iou=np.divide(tp,den,out=np.full(len(tp),np.nan),where=den>0)
    # background excluded; absent classes remain null, not perfect scores.
    return {'mean_room_iou':float(np.nanmean(iou[1:])) if np.isfinite(iou[1:]).any() else 0.,'iou':{c:float(iou[i]) if np.isfinite(iou[i]) else None for i,c in enumerate(CLASSES)},'confusion_matrix':cm.tolist()}
@torch.no_grad()
def evaluate(model,loader,device):
    model.eval();cm=np.zeros((len(CLASSES),len(CLASSES)),np.int64);tp=fp=fn=0
    for x,y,b in loader:
        pred,bpred=model(x.to(device));p=pred.argmax(1).cpu().numpy();t=y.numpy();valid=t!=IGNORE
        cm+=np.bincount((t[valid]*len(CLASSES)+p[valid]),minlength=len(CLASSES)**2).reshape(cm.shape)
        bp=bpred.sigmoid().cpu().numpy()>=.5;bt=b.numpy()>0;tp+=int((bp&bt&valid).sum());fp+=int((bp&~bt&valid).sum());fn+=int((~bp&bt&valid).sum())
    report=metrics(cm);report['boundary_f1']=2*tp/max(1,2*tp+fp+fn);return report

def train_cnn(data,out,epochs=20,batch=4,base=24,seed=42,device=None):
    load_manifest(data);seed_all(seed);out=Path(out);out.mkdir(parents=True,exist_ok=True);device=device or ('cuda' if torch.cuda.is_available() else 'cpu')
    ds={s:PlanData(data,s,s=='train') for s in ('train','val','test')};loaders={s:DataLoader(d,batch_size=batch,shuffle=s=='train') for s,d in ds.items()};model=UNet(len(CLASSES),base).to(device);opt=torch.optim.AdamW(model.parameters(),lr=1e-3)
    counts=np.zeros(len(CLASSES));
    for r in ds['train'].rows:
        with np.load(Path(data)/r['file']) as z:
            y=z['mask'];counts+=np.bincount(y[y!=IGNORE],minlength=len(CLASSES))
    weights=np.sqrt(counts.sum()/np.maximum(counts,1));weights=np.minimum(weights,20);weights=weights/weights.mean();weights=torch.tensor(weights,dtype=torch.float32,device=device)
    best=-1;history=[];size=ds['train'][0][0].shape[-1]
    for epoch in range(epochs):
        model.train();losses=[]
        for x,y,b in loaders['train']:
            x,y,b=x.to(device),y.to(device),b.to(device);opt.zero_grad();logits,edge=model(x)
            valid=y!=IGNORE
            if not valid.any():continue
            loss=F.cross_entropy(logits,y,weight=weights,ignore_index=IGNORE)+.4*F.binary_cross_entropy_with_logits(edge[valid],b[valid],pos_weight=torch.tensor(5.,device=device))
            loss.backward();opt.step();losses.append(loss.item())
        val=evaluate(model,loaders['val'],device);row={'epoch':epoch+1,'train_loss':float(np.mean(losses)),'val_mean_room_iou':val['mean_room_iou'],'val_boundary_f1':val['boundary_f1']};history.append(row);print(row,flush=True)
        if val['mean_room_iou']>best:
            best=val['mean_room_iou'];torch.save({'state':model.state_dict(),'classes':CLASSES,'base':base,'size':size,'seen_classes':np.flatnonzero(counts).tolist()},out/'cnn.pt')
    ck=torch.load(out/'cnn.pt',map_location=device,weights_only=True);model.load_state_dict(ck['state']);report={'history':history,'test':evaluate(model,loaders['test'],device),'train_sites':len({r['site'] for r in ds['train'].rows}),'data':str(data)};(out/'cnn_report.json').write_text(json.dumps(report,indent=2));return report

def train_xgb(data,out,seed=42,trees=250):
    load_manifest(data);df=pd.read_csv(Path(data)/'features.csv',dtype={'site':str});out=Path(out);out.mkdir(parents=True,exist_ok=True)
    for s in ('train','val','test'):
        if df[df.split==s].empty:raise ValueError('Missing feature rows for '+s)
    if any(df[df.split==s].site.isin(df[df.split==t].site).any() for s,t in [('train','val'),('train','test'),('val','test')]):raise ValueError('Feature split leakage')
    train,val,test=(df[df.split==s] for s in ('train','val','test'));le=LabelEncoder().fit(train.target);known=set(le.classes_)
    if len(known)<2:raise ValueError('Need at least two room classes in training')
    va=val[val.target.isin(known)];n=len(known);y=le.transform(train.target);freq=np.bincount(y);weights=np.sqrt(len(y)/freq[y]);weights/=weights.mean()
    model=XGBClassifier(n_estimators=trees,max_depth=5,learning_rate=.06,subsample=.85,colsample_bytree=.9,random_state=seed,n_jobs=2,objective='multi:softprob' if n>2 else 'binary:logistic',eval_metric='mlogloss' if n>2 else 'logloss')
    model.fit(train[list(FEATURES)],y,sample_weight=weights,eval_set=[(va[list(FEATURES)],le.transform(va.target))] if len(va) else None,verbose=False)
    p=le.inverse_transform(model.predict(test[list(FEATURES)]).astype(int));labels=sorted(set(test.target)|set(p));report={'macro_f1':float(f1_score(test.target,p,average='macro',zero_division=0)),'report':classification_report(test.target,p,labels=labels,target_names=[CLASSES[i] for i in labels],output_dict=True,zero_division=0),'confusion_matrix':confusion_matrix(test.target,p,labels=labels).tolist(),'labels':[CLASSES[i] for i in labels],'unseen_test_rooms':int((~test.target.isin(known)).sum()),'data':str(data)}
    model.save_model(out/'xgb.json');(out/'xgb_meta.json').write_text(json.dumps({'classes':le.classes_.tolist(),'features':FEATURES}));(out/'xgb_report.json').write_text(json.dumps(report,indent=2));return report

def main():
    p=argparse.ArgumentParser();p.add_argument('model',choices=['cnn','xgb','both']);p.add_argument('data');p.add_argument('out');p.add_argument('--epochs',type=int,default=20);p.add_argument('--batch',type=int,default=4);p.add_argument('--base',type=int,default=24);p.add_argument('--trees',type=int,default=250);p.add_argument('--device',default=None);p.add_argument('--threads',type=int,default=4);a=p.parse_args();torch.set_num_threads(a.threads)
    if a.model in ('cnn','both'):train_cnn(a.data,a.out,a.epochs,a.batch,a.base,device=a.device)
    if a.model in ('xgb','both'):print(train_xgb(a.data,a.out,trees=a.trees)['macro_f1'])
if __name__=='__main__':main()
