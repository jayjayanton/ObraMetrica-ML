import torch
from torch import nn
import torch.nn.functional as F
class Block(nn.Sequential):
    def __init__(self,a,b):
        super().__init__(nn.Conv2d(a,b,3,padding=1),nn.GroupNorm(4,b),nn.ReLU(inplace=True),nn.Conv2d(b,b,3,padding=1),nn.GroupNorm(4,b),nn.ReLU(inplace=True))
class UNet(nn.Module):
    """Small two-head U-Net: semantic classes plus room-boundary logits."""
    def __init__(self,nclasses,base=24):
        super().__init__();self.e1=Block(1,base);self.e2=Block(base,base*2);self.e3=Block(base*2,base*4);self.mid=Block(base*4,base*8);self.d3=Block(base*12,base*4);self.d2=Block(base*6,base*2);self.d1=Block(base*3,base);self.semantic=nn.Conv2d(base,nclasses,1);self.boundary=nn.Conv2d(base,1,1)
    def forward(self,x):
        a=self.e1(x);b=self.e2(F.max_pool2d(a,2));c=self.e3(F.max_pool2d(b,2));d=self.mid(F.max_pool2d(c,2))
        for skip,dec in ((c,self.d3),(b,self.d2),(a,self.d1)):
            d=dec(torch.cat([F.interpolate(d,size=skip.shape[-2:],mode='bilinear',align_corners=False),skip],dim=1))
        return self.semantic(d),self.boundary(d)[:,0]
