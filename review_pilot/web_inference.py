"""Inference-only runtime for the frozen geometry checkpoint, exported to ONNX at build time."""
import os
from pathlib import Path
import numpy as np
from affine import Affine
from scipy import ndimage
from shapely.geometry import shape
from rasterio.features import shapes
from obraml.schema import polygons
from obraml.data import draw_raster
UNITS={1:0.0254,2:0.3048,4:0.001,5:0.01,6:1.0}

def geometry_extract(foreground,boundary,t):
    foreground=foreground>=.50
    cores,_=ndimage.label(foreground&(boundary<=.60),structure=ndimage.generate_binary_structure(2,1))
    keep=np.bincount(cores.ravel())>=30;keep[0]=False;cores[~keep[cores]]=0
    if cores.max()>0:
        dist,idx=ndimage.distance_transform_edt(cores==0,return_indices=True)
        fill=(cores==0)&foreground&(dist<=2.);cores[fill]=cores[tuple(idx[:,fill])]
    result=[]
    for geo,_ in shapes(cores.astype(np.int32),mask=cores>0,transform=t,connectivity=4):
        for p in polygons(shape(geo)):
            p=p.simplify(abs(t.a),preserve_topology=True)
            if p.is_valid and p.area>0:result.append(p)
    return result

def predict(items,weights):
    if not items:raise ValueError('No recognized structural CAD linework.')
    model_path=Path(weights).with_suffix('.onnx')
    if not model_path.is_file():
        if os.getenv('OBRA_PUBLIC')=='1':raise RuntimeError('CNN model not available')
        from hybrid_pilot import predict as local_predict
        return local_predict(items,weights)
    import onnxruntime as ort
    size=512
    bounds=np.array([p.bounds for _,_,p in items]);lo=bounds[:,:2].min(0);hi=bounds[:,2:].max(0);side=float(max(hi-lo)*1.08);cx,cy=(lo+hi)/2;res=side/size
    if not np.isfinite(res) or res<=0 or res>.15:raise ValueError('Raster resolution outside model preparation limit; select smaller floor view')
    t=Affine(res,0,cx-side/2,0,-res,cy+side/2);im=draw_raster(items,t,size)
    opts=ort.SessionOptions();opts.intra_op_num_threads=1;opts.inter_op_num_threads=1;opts.enable_cpu_mem_arena=False;opts.enable_mem_pattern=False
    opts.graph_optimization_level=ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    session=ort.InferenceSession(str(model_path),sess_options=opts,providers=['CPUExecutionProvider'])
    fg,edge=session.run(None,{'image':im.astype(np.float32)[None,None]/255.})
    return geometry_extract(fg[0],edge[0],t),im,t
