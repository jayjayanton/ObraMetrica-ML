"""Public experimental preview. Single concurrent request, bounded bodies and isolated worker."""
import asyncio, json, math, os, signal, sys, tempfile, time
from pathlib import Path
from collections import deque
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.types import ASGIApp, Scope, Receive, Send
from dwg_conversion import converter_available, is_dwg_signature
ROOT=Path(__file__).resolve().parent
PUBLIC=os.getenv('OBRA_PUBLIC')=='1'
LIMIT_UPLOAD=8*1024*1024
LIMIT_EDIT=5*1024*1024
ROLES=('wall','opening','glazing','column','floor','floor_hatch','label','fixture','ignored','unknown')
app=FastAPI(title='ObraMétrica | Public experimental review',docs_url=None,redoc_url=None,openapi_url=None)
lock=asyncio.Lock();recent=deque(maxlen=12);recent_edits=deque(maxlen=90)
class LimitedBody:
    def __init__(self,app:ASGIApp):self.app=app
    async def __call__(self,scope:Scope,receive:Receive,send:Send):
        if scope['type']!='http':return await self.app(scope,receive,send)
        headers=dict(scope.get('headers',[])); path=scope.get('path','');method=scope.get('method','')
        origin=headers.get(b'origin',b'').decode('latin1')
        host=headers.get(b'host',b'').decode('latin1')
        # A single known frontend may submit drawings without leaving its workspace.
        # Do not enable cross-origin credentials, wildcard origins, or unrelated routes.
        pages_origin='https://jayjayanton.github.io'
        pages_api=origin==pages_origin and path in ('/api/analyze','/api/edit')
        if method=='OPTIONS' and pages_api:
            return await Response(status_code=204,headers={
                'Access-Control-Allow-Origin':pages_origin,
                'Access-Control-Allow-Methods':'POST, OPTIONS',
                'Access-Control-Allow-Headers':'Content-Type',
                'Access-Control-Max-Age':'300',
                'Vary':'Origin'
            })(scope,receive,send)
        if method=='POST':
            if origin and origin not in ('https://'+host,'http://'+host) and not pages_api:
                return await JSONResponse({'detail':'Cross-site submission blocked.'},403)(scope,receive,send)
            limit=LIMIT_UPLOAD+64*1024 if path=='/api/analyze' else 4096 if path=='/api/materials/import' else LIMIT_EDIT
            try:
                length=int(headers.get(b'content-length',b'0'))
                if length>limit or length<0:return await JSONResponse({'detail':'Request too large.'},413)(scope,receive,send)
            except ValueError:return await JSONResponse({'detail':'Invalid request length.'},400)(scope,receive,send)
            # Bounded buffering before parsing multipart/JSON. Reject chunked over-limit requests too.
            chunks=[];size=0
            while True:
                message=await receive()
                if message['type']=='http.disconnect':return
                body=message.get('body',b'');size+=len(body)
                if size>limit:return await JSONResponse({'detail':'Request too large.'},413)(scope,receive,send)
                chunks.append(body)
                if not message.get('more_body',False):break
            body=b''.join(chunks);sent=False
            orig=receive
            async def bounded():
                nonlocal sent
                if not sent:sent=True;return {'type':'http.request','body':body,'more_body':False}
                return await orig()
            receive=bounded
        async def secure(message):
            if message['type']=='http.response.start':
                message['headers']=list(message.get('headers',[]))+[(b'cache-control',b'no-store'),(b'x-content-type-options',b'nosniff'),(b'x-frame-options',b'DENY'),(b'referrer-policy',b'no-referrer'),(b'content-security-policy',b"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]
                if pages_api:
                    message['headers'] += [(b'access-control-allow-origin',pages_origin.encode()),(b'vary',b'Origin')]
            await send(message)
        await self.app(scope,receive,secure)
app.add_middleware(LimitedBody)
@app.get('/')
def index():return FileResponse(ROOT/'static'/'index.html',media_type='text/html')
@app.get('/demo.dxf')
def demo():
    path=ROOT/'static'/'demo_floor.dxf'
    if not path.is_file():raise HTTPException(404,'Synthetic demo unavailable in this build.')
    return FileResponse(path,media_type='application/dxf',filename='demo_floor.dxf')
@app.get('/quantity.js')
def quantity():return FileResponse(ROOT/'quantity.js',media_type='application/javascript')
@app.get('/quantities-ui.js')
def quantity_ui():return FileResponse(ROOT/'quantities-ui.js',media_type='application/javascript')
@app.get('/api/health')
def health():
    ready=(ROOT/'best_geometry.onnx').is_file() if PUBLIC else (ROOT/'best_geometry.pt').is_file()
    dwg_ready=converter_available()
    return JSONResponse({'status':'ok','cad_geometry':'ready','dwg_conversion':'ready' if dwg_ready else 'unavailable','supported_formats':['dxf','dwg'] if dwg_ready else ['dxf'],'cnn':'ready' if ready else 'missing','cnn_required_for_cad':False,'mode':'experimental','max_upload_mib':8})
@app.get('/suppliers.js')
def suppliers_js():return FileResponse(ROOT/'suppliers.js',media_type='application/javascript')
@app.get('/suppliers-ui.js')
def suppliers_ui():return FileResponse(ROOT/'suppliers-ui.js',media_type='application/javascript')
@app.get('/suppliers.css')
def suppliers_css():return FileResponse(ROOT/'suppliers.css',media_type='text/css')
@app.get('/product-link.js')
def product_link_js():return FileResponse(ROOT/'product-link.js',media_type='application/javascript')
@app.post('/api/materials/import')
async def materials_import(req:Request):
    from product_import import import_url
    from starlette.concurrency import run_in_threadpool
    try:
        body=await req.body()
        if len(body)>4096:raise HTTPException(413,'Product URL too long.')
        x=json.loads(body)
        if not isinstance(x,dict) or set(x)!={'url'}:raise ValueError()
        return await run_in_threadpool(import_url,x['url'])
    except (ValueError,TypeError,KeyError):raise HTTPException(400,'Invalid product URL.')
@app.get('/api/materials/search')
def materials_search(material:str='porcelain',finish:str='any',min_price_m2:float=0,max_price_m2:float=30):
    from supplier_feed import search,FeedUnavailable
    try:return search(material,finish,min_price_m2,max_price_m2)
    except ValueError:raise HTTPException(400,'Invalid material or price filters.')
    except FeedUnavailable:raise HTTPException(503,'Authorized supplier catalog is unavailable.')
@app.get('/api/roles')
def roles():return {'roles':ROLES}
async def stop_worker(child):
    """Stop the worker and its native converter before deleting request files."""
    try:
        if os.name=='posix':os.killpg(child.pid,signal.SIGKILL)
        elif child.returncode is None:child.kill()
    except ProcessLookupError:pass
    await child.wait()

async def work(payload,content=None):
    if lock.locked():raise HTTPException(429,'Another drawing or edit is being processed. Try again shortly.')
    async with lock:
        if content is not None and PUBLIC:
            now=time.monotonic()
            while recent and now-recent[0]>60:recent.popleft()
            if len(recent)>=5:raise HTTPException(429,'Preview rate limit. Try again in a minute.')
            recent.append(now)
        if content is None and PUBLIC:
            now=time.monotonic()
            while recent_edits and now-recent_edits[0]>60:recent_edits.popleft()
            if len(recent_edits)>=60:raise HTTPException(429,'Preview edit limit. Try again shortly.')
            recent_edits.append(now)
        with tempfile.TemporaryDirectory(prefix='obra-review-') as td:
            d=Path(td);(d/'request.json').write_text(json.dumps(payload),encoding='utf-8')
            if content is not None:
                source_format=payload.get('source_format','dxf')
                if source_format not in ('dxf','dwg'):raise HTTPException(400,'Unsupported drawing format.')
                (d/('drawing.'+source_format)).write_bytes(content)
            # Native conversion temporary files remain inside this request directory,
            # including when a timed-out worker cannot run its own cleanup handlers.
            env=dict(os.environ,OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1',TMPDIR=td)
            child=await asyncio.create_subprocess_exec(sys.executable,str(ROOT/'public_worker.py'),td,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL,env=env,start_new_session=os.name=='posix')
            try:await asyncio.wait_for(child.wait(),timeout=85)
            except (asyncio.TimeoutError,asyncio.CancelledError):
                await stop_worker(child)
                raise HTTPException(504,'Processing time limit reached. Try a smaller single-floor drawing.')
            finally:
                if child.returncode is None:await stop_worker(child)
            result=d/'result.json'
            if child.returncode!=0 or not result.is_file() or result.stat().st_size>16*1024*1024:raise HTTPException(422,'Drawing exceeded processing limits or could not be interpreted.')
            out=json.loads(result.read_text());
            if not out.get('ok'):raise HTTPException(422,out.get('error','Could not process drawing.'))
            return out['result']
@app.post('/api/analyze')
async def analyze_file(file:UploadFile=File(...),metres_per_unit:str=Form(''),roles_json:str=Form('{}')):
    name=(file.filename or '').replace('\\','/').split('/')[-1][:160]
    source_format=Path(name).suffix.lower().lstrip('.')
    if source_format not in ('dxf','dwg'):
        await file.close()
        raise HTTPException(400,'Upload a DWG or DXF drawing.')
    b=await file.read(LIMIT_UPLOAD+1);await file.close()
    if len(b)>LIMIT_UPLOAD:raise HTTPException(413,'Drawing limit: 8 MiB.')
    if not b.strip():raise HTTPException(400,'Empty drawing.')
    if source_format=='dwg':
        if not is_dwg_signature(b[:6]):raise HTTPException(400,'Invalid DWG signature. Upload an original DWG file.')
        if not converter_available():raise HTTPException(503,'DWG conversion is temporarily unavailable. Please try again later.')
    try:
        factor=float(metres_per_unit) if metres_per_unit else None
        if factor is not None and (not math.isfinite(factor) or factor<1e-8 or factor>1000):raise ValueError()
        roles=json.loads(roles_json)
        if not isinstance(roles,dict) or len(roles)>1000 or any(not isinstance(k,str) or len(k)>255 or v not in ROLES for k,v in roles.items()):raise ValueError()
    except (ValueError,TypeError):raise HTTPException(400,'Invalid unit or layer settings.')
    return await work({'mode':'analyze','filename':name,'source_format':source_format,'factor':factor,'roles':roles},b)
@app.post('/api/edit')
async def edit(req:Request):
    try:
        x=await req.json();p=x['project'];op=x['operation'];
        if not isinstance(p,dict) or not isinstance(op,dict) or not isinstance(p.get('rooms'),list) or len(p['rooms'])>1000:raise ValueError()
    except (ValueError,TypeError,KeyError):raise HTTPException(400,'Invalid edit payload.')
    return await work({'mode':'edit','project':p,'operation':op})
