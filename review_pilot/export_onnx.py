"""Export the frozen checkpoint with stable explicit GroupNorm and verify both heads."""
from pathlib import Path
import copy
import hashlib
import numpy as np
import torch
from torch import nn
import onnx
import onnxruntime as ort
from obraml.models import UNet

root=Path(__file__).resolve().parent
weights=root/'best_geometry.pt'
target=root/'best_geometry.onnx'
assert hashlib.sha256(weights.read_bytes()).hexdigest()=='fd6fe88bbea738a714b3eb4d4d4886985be49e44b6635318535b2556ffec2da0','Wrong checkpoint'
ck=torch.load(weights,map_location='cpu',weights_only=True)
assert ck['classes']==['background','room_interior'] and ck['size']==512
base=UNet(2,ck['base']);base.load_state_dict(ck['state']);base.eval();torch.set_num_threads(1)

class StableGroupNorm(nn.Module):
    """Same trained affine parameters and biased variance as PyTorch GroupNorm.
    Export centered reductions explicitly instead of delegating normalization to an
    ONNX InstanceNormalization kernel; use float64 reductions to avoid accumulated
    rounding error over near-constant, large blueprint regions.
    """
    def __init__(self,n):
        super().__init__()
        self.groups=n.num_groups;self.eps=n.eps
        self.weight=nn.Parameter(n.weight.detach().clone())
        self.bias=nn.Parameter(n.bias.detach().clone())
    def forward(self,x):
        y=x.reshape(x.shape[0],self.groups,-1).double()
        z=y-y.mean(dim=-1,keepdim=True)
        z=z*torch.rsqrt((z*z).mean(dim=-1,keepdim=True)+self.eps)
        return z.float().reshape(x.shape)*self.weight[None,:,None,None]+self.bias[None,:,None,None]

export_base=copy.deepcopy(base)
for m in export_base.modules():
    for name,ch in list(m.named_children()):
        if isinstance(ch,nn.GroupNorm):setattr(m,name,StableGroupNorm(ch))
export_base.eval()

class Wrapped(nn.Module):
    def __init__(self,model):super().__init__();self.model=model
    def forward(self,x):
        logits,edge=self.model(x);return logits.softmax(1)[:,1],edge.sigmoid()

reference=Wrapped(base).eval();model=Wrapped(export_base).eval()
x=torch.zeros(1,1,512,512)
torch.onnx.export(model,x,str(target),input_names=['image'],output_names=['foreground','boundary'],opset_version=17,do_constant_folding=True)
onnx.checker.check_model(str(target))
opts=ort.SessionOptions();opts.intra_op_num_threads=1;opts.inter_op_num_threads=1
opts.graph_optimization_level=ort.GraphOptimizationLevel.ORT_DISABLE_ALL
opts.enable_cpu_mem_arena=False;opts.enable_mem_pattern=False
sess=ort.InferenceSession(str(target),sess_options=opts,providers=['CPUExecutionProvider'])
lines=np.ones((1,1,512,512),np.float32)
lines[:,:,30:34,30:482]=0;lines[:,:,478:482,30:482]=0
lines[:,:,30:482,30:34]=0;lines[:,:,30:482,478:482]=0;lines[:,:,30:482,254:258]=0
inputs=[('black',np.zeros((1,1,512,512),np.float32)),('white',np.ones((1,1,512,512),np.float32)),('noise',np.random.default_rng(42).uniform(0,1,(1,1,512,512)).astype('float32')),('plan_lines',lines)]
for name,arr in inputs:
    with torch.inference_mode():expected=reference(torch.from_numpy(arr));equivalent=model(torch.from_numpy(arr))
    actual=sess.run(None,{'image':arr})
    for head,p,e,q in zip(('foreground','boundary'),expected,equivalent,actual):
        np.testing.assert_allclose(p.numpy(),e.numpy(),atol=2e-4,rtol=2e-4,err_msg=name+' '+head+' explicit GroupNorm')
        print(name,head,'ONNX max abs difference',float(np.max(np.abs(p.numpy()-q))),flush=True)
        np.testing.assert_allclose(p.numpy(),q,atol=2e-4,rtol=2e-4,err_msg=name+' '+head+' exported model')
print('Verified ONNX parity with frozen CNN; build model ready.',flush=True)
