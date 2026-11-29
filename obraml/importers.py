"""Local document rendering: raster/PDF pages and selected CAD model/layout views.
CAD import renders supported 2D elements only; not a BIM or certified CAD reader.
"""
from pathlib import Path
import io,shutil,subprocess,tempfile,math
import numpy as np
from PIL import Image,ImageDraw,ImageFont,ImageOps
MAX_PIXELS=30_000_000
Image.MAX_IMAGE_PIXELS=MAX_PIXELS

def load_image(data):
    with Image.open(io.BytesIO(data)) as im:
        if im.width*im.height>MAX_PIXELS:raise ValueError('Image pixel limit exceeded')
        im=ImageOps.exif_transpose(im).convert('RGBA');bg=Image.new('RGBA',im.size,'white');bg.alpha_composite(im);return bg.convert('RGB')
def pdf_page(data,page=0):
    import pypdfium2 as pdfium
    doc=pdfium.PdfDocument(data)
    try:
        if len(doc)>30:raise ValueError('PDF page limit: 30')
        if not 0<=page<len(doc):raise ValueError('Page index out of range')
        pg=doc[page]
        try:
            w,h=pg.get_size();scale=min(2.5,1800/max(w,h));bitmap=pg.render(scale=scale)
            try:im=bitmap.to_pil().convert('RGB').copy()
            finally:bitmap.close()
        finally:pg.close()
        return im,{'page':page,'page_count':len(doc),'warnings':['PDF rendered as pixels; confirm scale and sheet scope.']},[]
    finally:doc.close()

def cad_page(data,ext,page=0):
    import ezdxf
    from ezdxf import path as ezpath
    from ezdxf.addons import odafc
    with tempfile.TemporaryDirectory(prefix='obraml-') as td:
        path=Path(td)/('input.'+ext);path.write_bytes(data)
        if ext=='dwg':
            if not data.startswith(b'AC10'):raise ValueError('Invalid DWG header')
            if odafc.is_installed():doc=odafc.readfile(path,audit=True)
            elif shutil.which('dwg2dxf'):
                dst=Path(td)/'converted.dxf';subprocess.run(['dwg2dxf','-o',str(dst),str(path)],cwd=td,capture_output=True,timeout=60,check=True);doc=ezdxf.readfile(dst)
            else:raise ValueError('DWG converter unavailable; export as DXF or PDF')
        else:doc=ezdxf.readfile(path)
        layouts=list(doc.layouts);n=len(layouts)
        if not 0<=page<n:raise ValueError('CAD layout index out of range')
        layout=layouts[page];paths=[];texts=[];skipped=0;zs=[];limit=25000
        def visit(e,depth=0):
            nonlocal skipped
            if depth>6 or len(paths)+len(texts)>=limit:skipped+=1;return
            try:
                typ=e.dxftype()
                layer=doc.layers.get(e.dxf.get('layer','0'))
                if layer.is_off() or layer.is_frozen():return
                if typ=='INSERT':
                    for child in e.virtual_entities():visit(child,depth+1)
                    for a in e.attribs:visit(a,depth+1)
                elif typ=='LINE':
                    a,b=e.dxf.start,e.dxf.end;paths.append([(float(a.x),float(a.y)),(float(b.x),float(b.y))]);zs.extend([float(a.z),float(b.z)])
                elif typ in ('LWPOLYLINE','POLYLINE','ARC','CIRCLE','SPLINE','ELLIPSE'):
                    p=ezpath.make_path(e);verts=list(p.flattening(max(.001,float(p.bbox().size.magnitude)/500) if hasattr(p,'bbox') else .01,segments=4));pts=[(float(v.x),float(v.y)) for v in verts];zs.extend(float(v.z) for v in verts)
                    if len(pts)>1:paths.append(pts)
                elif typ in ('TEXT','MTEXT','ATTRIB','ATTDEF'):
                    pos=e.dxf.insert;text=e.plain_text() if hasattr(e,'plain_text') else str(e.dxf.text);texts.append((float(pos.x),float(pos.y),text[:100]));zs.append(float(pos.z))
                else:skipped+=1
            except Exception:skipped+=1
        for e in layout:visit(e)
        pts=np.array([v for p in paths for v in p],dtype=float)
        if len(pts)<2 or not np.isfinite(pts).all():raise ValueError('No usable 2D line geometry in this layout')
        lo=pts.min(0);hi=pts.max(0);span=hi-lo;long=max(span)
        if long<=0:raise ValueError('Degenerate CAD extents')
        scale=1500/long;pad=30;w=max(2,math.ceil(span[0]*scale)+2*pad);h=max(2,math.ceil(span[1]*scale)+2*pad)
        def xy(x,y):return ((x-lo[0])*scale+pad,(hi[1]-y)*scale+pad)
        im=Image.new('RGB',(w,h),'white');draw=ImageDraw.Draw(im)
        for p in paths:draw.line([xy(x,y) for x,y in p],fill=(25,25,25),width=2)
        labels=[]
        for x,y,t in texts:
            if not math.isfinite(x+y):continue
            px,py=xy(x,y)
            if 0<=px<w and 0<=py<h:labels.append({'x':px,'y':py,'text':t})
        unit={1:.0254,2:.3048,4:.001,5:.01,6:1,7:1000,10:.9144,14:.1}.get(int(doc.header.get('$INSUNITS',0) or 0));model=layout.name.lower()=='model'
        warnings=['CAD rendered as 2D linework; model space/layout is not necessarily one floor. Viewports, XREFs, unsupported entities and hidden layers may be omitted. Confirm units and scope.']
        if skipped:warnings.append(f'{skipped} entities skipped or not supported.')
        if zs and max(zs)-min(zs)>1e-6:warnings.append('Variable elevation; this is a 2D projection, not a 3D measurement.')
        return im,{'page':page,'page_count':n,'layout':layout.name,'suggested_metres_per_pixel':unit/scale if model and unit else None,'warnings':warnings},labels

def render_document(data,ext,page=0):
    if ext in ('png','jpg','jpeg'):
        if page!=0:raise ValueError('Image has one page')
        return load_image(data),{'page':0,'page_count':1,'warnings':[]},[]
    if ext=='pdf':return pdf_page(data,page)
    if ext in ('dxf','dwg'):return cad_page(data,ext,page)
    raise ValueError('Unsupported format')
