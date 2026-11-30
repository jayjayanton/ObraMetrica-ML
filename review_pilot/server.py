"""Run locally: python server.py -- Windows/macOS/Linux. Never expose this prototype to the public internet."""
import json, tempfile
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from engine import analyze, ROLES
from editor import apply_edit
ROOT=Path(__file__).resolve().parent
app=FastAPI(title='ObraMétrica | Review pilot')
@app.get('/',response_class=HTMLResponse)
def index():return (ROOT/'static'/'index.html').read_text(encoding='utf-8')
@app.get('/quantity.js')
def quantity_js():return FileResponse(ROOT/'quantity.js',media_type='application/javascript')
@app.get('/quantities-ui.js')
def quantities_js():return FileResponse(ROOT/'quantities-ui.js',media_type='application/javascript')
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
@app.post('/api/analyze')
async def analyze_file(file:UploadFile=File(...),metres_per_unit:str=Form(''),roles_json:str=Form('{}')):
    if not (file.filename or '').lower().endswith('.dxf'):raise HTTPException(400,'This pilot accepts DXF. Convert DWG locally first.')
    b=await file.read(35*1024*1024+1)
    if len(b)>35*1024*1024:raise HTTPException(413,'Maximum DXF size is 35 MiB.')
    try:
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/Path(file.filename).name;path.write_bytes(b)
            out=analyze(path,ROOT/'best_geometry.pt',float(metres_per_unit) if metres_per_unit else None,json.loads(roles_json));out['scale_confirmed']=False;return out
    except Exception as e:raise HTTPException(422,str(e)) from e
@app.post('/api/edit')
async def edit(req:Request):
    b=await req.body()
    if len(b)>15*1024*1024:raise HTTPException(413,'Project too large.')
    try:
        x=json.loads(b);p,selection=apply_edit(x['project'],x['operation']);return {'project':p,'selection':selection}
    except Exception as e:raise HTTPException(422,str(e)) from e
if __name__=='__main__':
    import uvicorn
    uvicorn.run(app,host='127.0.0.1',port=8765)
