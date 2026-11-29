"""Private local inference API; authenticated research service, not internet-hardened."""
import os,hmac,io,base64,threading,math
from pathlib import Path
from fastapi import FastAPI,UploadFile,File,Form,Header,HTTPException
from starlette.concurrency import run_in_threadpool
from .importers import render_document
from .infer import Engine
app=FastAPI(title='ObraMétrica ML — research',version='0.1.0',docs_url=None,redoc_url=None)
LOCK=threading.BoundedSemaphore(1);MODEL=None;MAX_BYTES=35*1024*1024

def auth(authorization):
    secret=os.environ.get('OBRAML_API_TOKEN','')
    if len(secret)<32:raise HTTPException(503,'Private service not configured')
    if not hmac.compare_digest(authorization or '',f'Bearer {secret}'):raise HTTPException(401,'Unauthorized')
@app.get('/health')
def health():
    return {'status':'research','model_files_present':(Path(os.environ.get('OBRAML_MODELS','models'))/'cnn.pt').is_file(),'production_ready':False}
def execute(data,ext,page,scale):
    global MODEL
    if not LOCK.acquire(blocking=False):raise HTTPException(429,'Another analysis is running')
    try:
        if MODEL is None:
            try:MODEL=Engine(os.environ.get('OBRAML_MODELS','models'),os.environ.get('OBRAML_DEVICE','cpu'))
            except FileNotFoundError:raise HTTPException(503,'Train and validate the models first')
        im,meta,labels=render_document(data,ext,page);result=MODEL.analyze(im,scale,labels=labels);result['document']=meta;result['warnings']+=meta['warnings'];buf=io.BytesIO();im.save(buf,format='PNG');result['image']='data:image/png;base64,'+base64.b64encode(buf.getvalue()).decode('ascii');return result
    finally:LOCK.release()
@app.post('/v1/analyze')
async def analyze(file:UploadFile=File(...),page:int=Form(0),metres_per_pixel:float|None=Form(None),authorization:str|None=Header(None)):
    auth(authorization)
    try:
        if page<0:raise HTTPException(422,'Invalid page index')
        if metres_per_pixel is not None and (not math.isfinite(metres_per_pixel) or not 0<metres_per_pixel<100):raise HTTPException(422,'Invalid scale')
        ext=Path(file.filename or '').suffix.lower().lstrip('.');data=await file.read(MAX_BYTES+1)
        if not data or len(data)>MAX_BYTES:raise HTTPException(413,'File must be 1 byte to 35 MB')
        try:return await run_in_threadpool(execute,data,ext,page,metres_per_pixel)
        except HTTPException:raise
        except Exception as e:raise HTTPException(422,'Document or model processing failed: '+str(e)[:160]) from e
    finally:await file.close()
