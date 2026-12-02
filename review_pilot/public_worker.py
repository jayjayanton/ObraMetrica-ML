"""Bounded one-request process; customer drawings are never persisted beyond processing."""
import json, sys, os
from pathlib import Path
if os.name=='posix':
    import resource
    resource.setrlimit(resource.RLIMIT_CPU,(70,75))
    resource.setrlimit(resource.RLIMIT_FSIZE,(20*1024*1024,20*1024*1024))
ROOT=Path(__file__).resolve().parent
folder=Path(sys.argv[1]); request=json.loads((folder/'request.json').read_text());mode=request['mode']
try:
    if mode=='analyze':
        source_format=request.get('source_format','dxf')
        if source_format=='dwg':
            from dwg_conversion import analyze_dwg
            p=analyze_dwg(folder/'drawing.dwg',metres_per_unit=request['factor'],overrides=request['roles'])
        elif source_format=='dxf':
            from engine import analyze
            p=analyze(folder/'drawing.dxf',metres_per_unit=request['factor'],overrides=request['roles'])
            p['metadata']['source_format']='dxf'
        else:raise ValueError('Unsupported drawing format.')
        p['scale_confirmed']=False;p['metadata']['source']=request['filename'];result=p
    elif mode=='edit':
        from editor import apply_edit
        p,selection=apply_edit(request['project'],request['operation']);result={'project':p,'selection':selection}
    else:raise ValueError('Unsupported operation.')
    (folder/'result.json').write_text(json.dumps({'ok':True,'result':result},allow_nan=False),encoding='utf-8')
except (ValueError,KeyError,TypeError,IndexError) as e:
    # No arbitrary exception text / customer content is sent in public errors or logs.
    message=str(e)[:240] if os.getenv('OBRA_PUBLIC')!='1' else 'Could not process this geometry. Check drawing units, file structure or edit validity.'
    (folder/'result.json').write_text(json.dumps({'ok':False,'error':message}),encoding='utf-8')
except Exception:
    (folder/'result.json').write_text(json.dumps({'ok':False,'error':'Drawing could not be processed. Try a smaller, valid single-floor DWG or DXF.'}),encoding='utf-8')
