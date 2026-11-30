"""Export and validate the exact frozen private checkpoint; never retrain."""
from pathlib import Path
import hashlib
import numpy as np
import torch
from torch import nn
import onnx
import onnxruntime as ort
from obraml.models import UNet
root=Path(__file__).resolve().parent
weights=root/'best_geometry.pt'; target=root/'best_geometry.onnx'
assert hashlib.sha256(weights.read_bytes()).hexdigest()=='fd6fe88bbea738a714b3eb4d4d4886985be49e44b6635318535b2556ffec2da0','Wrong checkpoint'
ck=torch.load(weights,map_location='cpu',weights_only=True)
assert ck['classes']==['background','room_interior'] and ck['size']==512
base=UNet(2,ck['base']);base.load_state_dict(ck['state']);base.eval();torch.set_num_threads(1)
class Wrapped(nn.Module):
    def __init__(self,model):super().__init__();self.model=model
    def forward(self,x):
        logits,edge=self.model(x);return logits.softmax(1)[:,1],edge.sigmoid()
model=Wrapped(base).eval(); x=torch.zeros(1,1,512,512)
torch.onnx.export(model,x,str(target),input_names=['image'],output_names=['foreground','boundary'],opset_version=17,do_constant_folding=True)
onnx.checker.check_model(str(target));opts=ort.SessionOptions();opts.intra_op_num_threads=1;opts.inter_op_num_threads=1;sess=ort.InferenceSession(str(target),sess_options=opts,providers=['CPUExecutionProvider'])
for arr in [np.ones((1,1,512,512),np.float32),np.random.default_rng(42).uniform(0,1,(1,1,512,512)).astype('float32')]:
    with torch.inference_mode(): expected=model(torch.from_numpy(arr))
    actual=sess.run(None,{'image':arr})
    for p,q in zip(expected,actual): np.testing.assert_allclose(p.numpy(),q,atol=2e-4,rtol=2e-4)
print('Verified ONNX parity with frozen CNN; build model ready.')
