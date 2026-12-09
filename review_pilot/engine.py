"""Experimental DXF room extraction. Coordinates are metres, not map coordinates.
No printed area is used to construct or resize a room. All candidates are unreviewed.
Only modelspace, one selected plan; no automatic floor or building identification.
"""
import argparse, collections, hashlib, json, math, re, unicodedata
from pathlib import Path
import ezdxf
from ezdxf import bbox
from ezdxf.path import from_hatch, make_path
from ezdxf.disassemble import recursive_decompose
import numpy as np
from shapely import STRtree, make_valid, set_precision
from shapely.geometry import Polygon, Point, LineString, mapping, shape, box
from shapely.ops import unary_union, polygonize, split
from shapely.affinity import rotate, translate
from obraml.schema import polygons
UNITS={1:0.0254,2:0.3048,4:0.001,5:0.01,6:1.0}

MIN_AREA=.5
MAX_ENTITIES=25000
MAX_SEGMENTS=150000
GRID=.001
ROLES=('wall','opening','glazing','column','floor','floor_hatch','label','fixture','ignored','unknown')

class VertexBudgetExceeded(ValueError):
    """Stop the drawing import when the shared limit is reached."""

def norm(s):
    return ''.join(c for c in unicodedata.normalize('NFKD',s.lower()) if not unicodedata.combining(c))
def layer_role(layer):
    s=norm(layer)
    if re.search(r'(area[-_ ]?iden|room[-_ ]?(tag|label)|ambiente[-_ ]?(texto|label)|room[-_ ]?text)',s):return 'label'
    if re.search(r'(anno|dimension|cota|grid|eje|text|title|mobili|furn|electric|elec|lite|symbol|simbol)',s):return 'ignored'
    if re.search(r'(wall|muro|pared|partition|tabique)',s):return 'wall'
    if re.search(r'(door|puerta)',s):return 'opening'
    if re.search(r'(glaz|window|ventana|vidrio)',s):return 'glazing'
    if re.search(r'(cols|column|columna|pillar|pilar)',s):return 'column'
    if re.search(r'(flor|floor|piso|suelo|solado)',s):return 'floor_hatch' if re.search(r'(patt|hatch|achur)',s) else 'floor'
    if re.search(r'(sanr|fixt|sanitar|case|equip|cocina)',s):return 'fixture'
    return 'unknown'
def parts(g):return list(polygons(g))
def lineparts(g):
    if g.is_empty:return []
    if g.geom_type in ('LineString','LinearRing'):return [LineString(g)]
    if hasattr(g,'geoms'):return [l for p in g.geoms for l in lineparts(p)]
    return []
def digest(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        for b in iter(lambda:f.read(1024**2),b''):h.update(b)
    return h.hexdigest()
def parse_area(s):
    m=re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*(?:m\s*(?:²|2|\^2)|sq\s*m)\s*',s,re.I)
    return float(m.group(1).replace(',','.')) if m else None

def read_dxf(path,metres_per_unit=None,overrides=None):
    doc=ezdxf.readfile(path); m=doc.modelspace(); factor=float(metres_per_unit or UNITS.get(int(doc.units),0));
    if not math.isfinite(factor) or factor<=0:raise ValueError('Drawing units unknown; supply metres per drawing unit.')
    if len(m)>MAX_ENTITIES:raise ValueError('Too many top-level entities; select a single floor drawing.')
    overrides=overrides or {}; roles={l.dxf.name:overrides.get(l.dxf.name,layer_role(l.dxf.name)) for l in doc.layers}
    if set(roles.values())-set(ROLES):raise ValueError('Unknown layer role')
    count=collections.Counter(); skipped=collections.Counter(); total=0; data={k:[] for k in ('walls','wall_lines','floor_lines','glazing','opening_lines','thresholds','fixtures','floor_shells','label_boxes','texts','display')};
    def xy(v):return (float(v.x)*factor,float(v.y)*factor)
    def collect_vertices(vertices):
        nonlocal total
        points = []
        for vertex in vertices:
            total += 1
            if total > MAX_SEGMENTS:
                raise VertexBudgetExceeded('Drawing exceeds supported vertex budget; select smaller floor.')
            points.append(xy(vertex))
        return points
    def paths(e):
        try:
            if e.dxftype()=='LINE':
                vertices = (e.dxf.start, e.dxf.end)
            else:
                vertices = make_path(e).flattening(.002/factor,segments=4)
            points = collect_vertices(vertices)
            if len(points) < 2:
                return []
            line = LineString(points)
            return [line] if line.length > 1e-8 and np.isfinite(line.bounds).all() else []
        except VertexBudgetExceeded:
            raise
        except (ValueError,TypeError,NotImplementedError,AttributeError,ezdxf.DXFError):return []
    def hatch(e):
        ps=[]
        for p in from_hatch(e):
            vv=collect_vertices(p.flattening(.001/factor,segments=4))
            if len(vv)>=4:ps.extend(parts(make_valid(Polygon(vv))))
        # Original hatch may contain masks; floor shells remain only supplementary evidence.
        g=Polygon()
        for p in ps:g=g.symmetric_difference(p)
        return g,ps
    def block_lines(e):
        ls=[]
        for v in recursive_decompose([e]):ls.extend(paths(v))
        return ls
    for e in m:
        l=e.dxf.layer; role=roles.get(l,layer_role(l)); t=e.dxftype();count[(l,role)]+=1
        if role in ('ignored','unknown'):continue
        try:
            if t in ('TEXT','MTEXT','ATTRIB') and role=='label':
                s=e.plain_text() if hasattr(e,'plain_text') else e.dxf.text; s=s.strip();p=Point(xy(e.dxf.insert)); data['texts'].append({'text':s,'point':[p.x,p.y],'handle':e.dxf.handle});continue
            if role=='label':
                if t=='LWPOLYLINE' and e.closed:
                    pp=paths(e)
                    if pp:
                        g=Polygon(pp[0]);
                        if g.is_valid and g.area>0:data['label_boxes'].append(g)
                continue
            if t=='HATCH' and role in ('wall','column','floor_hatch','floor'):
                g,ps=hatch(e)
                if role in ('wall','column'):data['walls']+=parts(g)
                else:data['floor_shells'] += [p for p in ps if p.area>=MIN_AREA]
                continue
            ls=block_lines(e) if t=='INSERT' else paths(e)
            if not ls:skipped[(l,t)]+=1;continue
            if role in ('wall','column'):
                data['wall_lines']+=ls
                if role=='column':data['walls']+=list(polygonize(unary_union(ls)))
            elif role=='floor':data['floor_lines']+=ls
            elif role=='fixture':data['fixtures']+=ls
            elif role in ('opening','glazing'):
                data['opening_lines']+=ls
                if role=='glazing':data['glazing']+=ls
                if t=='INSERT' and (role=='opening' or not re.search(r'cwm|mullion|montante',norm(l))):
                    # Block-local X is a hypothesis for the threshold axis, not a general door-width decoder.
                    b=bbox.extents(doc.blocks[e.dxf.name]);a,z=sorted([b.extmin.x*factor*e.dxf.xscale,b.extmax.x*factor*e.dxf.xscale]); x,y=xy(e.dxf.insert)
                    if .05<z-a<5:
                        seg=translate(rotate(LineString([(a,0),(z,0)]),e.dxf.rotation,origin=(0,0)),x,y)
                        data['thresholds'].append({'line':seg,'role':role,'handle':e.dxf.handle,'block':e.dxf.name})
        except VertexBudgetExceeded:
            raise
        except (ValueError,TypeError,NotImplementedError,AttributeError,ezdxf.DXFError):
            skipped[(l,t)]+=1
    if not data['walls'] and not data['wall_lines']:raise ValueError('No recognized wall geometry. Assign wall layers explicitly.')
    data['wall']=unary_union(data['walls']) if data['walls'] else Polygon()
    data['metadata']={'source':Path(path).name,'unit_code':int(doc.units),'metres_per_unit':factor,'unit_source':'override' if metres_per_unit else 'DXF header; confirm before review','entity_count':len(m),'layer_roles':[{'layer':l,'role':r,'count':v} for (l,r),v in sorted(count.items())],'skipped':[{'layer':l,'type':t,'count':v} for (l,t),v in skipped.items()],'scope':'modelspace, single selected plan; Z and paper layouts are not independently reconstructed'}
    return data

def associate_labels(d):
    """Prefer actual annotation frames, then nearest unused name. Text is evidence, not ground truth."""
    anchors = []
    names = []
    for text in d['texts']:
        area = parse_area(text['text'])
        if area is None:
            names.append(text)
        else:
            anchors.append((text, area))
    if not anchors:
        return [{'id': f'L{i}', 'name': t['text'], 'point': t['point'],
                 'printed_area_m2': None, 'association': 'name_only',
                 'source_handles': [t['handle']]} for i, t in enumerate(names, 1)]

    anchor_points = [Point(a['point']) for a, _ in anchors]
    name_points = [Point(t['point']) for t in names]
    anchor_index = STRtree(anchor_points)
    name_index = STRtree(name_points)
    frames = d['label_boxes']
    frame_index = STRtree([frame.buffer(.01) for frame in frames])

    # Assign nearby fragments once. Equidistant anchors use drawing order.
    nearest_names = collections.defaultdict(list)
    for i, point in enumerate(name_points):
        matches, distances = anchor_index.query_nearest(point, max_distance=.85, return_distance=True)
        if len(matches) and distances[0] < .85:
            nearest_names[min(matches)].append(i)

    used = set()
    labels = []
    for i, (anchor, area) in enumerate(anchors):
        matches = frame_index.query(anchor_points[i], predicate='covered_by')
        framed = []
        if len(matches):
            frame = min(matches, key=lambda j: (frames[j].area, j))
            framed = sorted(name_index.query(frames[frame].buffer(.02), predicate='covers'))
        # Frame matches precede nearest-only matches when two baselines coincide.
        candidates = dict.fromkeys([*framed, *nearest_names[i]])
        near = [names[j] for j in candidates if names[j]['handle'] not in used]
        near.sort(key=lambda t: -t['point'][1])
        used.update(t['handle'] for t in near)
        association = 'area_only'
        if near:
            association = 'annotation_frame' if len(matches) else 'nearest_text'
        labels.append({
            'id': f'L{i+1}', 'name': ' '.join(t['text'] for t in near) or f'Espacio {i+1}',
            'point': anchor['point'], 'printed_area_m2': area, 'association': association,
            'source_handles': [anchor['handle'], *(t['handle'] for t in near)],
        })
    return labels

def hits(p,labels):return [l for l in labels if p.covers(Point(l['point']))]
def extend(l,amount):
    a=np.array(l.coords[0]); b=np.array(l.coords[-1]); u=(b-a)/np.linalg.norm(b-a);return LineString([a-u*amount,b+u*amount])
def cad_faces(d,extension=.03):
    lines=[*d['wall_lines'],*d['floor_lines'],*d['glazing'],*[extend(o['line'],extension) for o in d['thresholds']]]
    if not d['wall'].is_empty:lines.append(d['wall'].boundary)
    graph=unary_union([set_precision(l,GRID) for l in lines if not l.is_empty]);
    return [p for p in polygonize(graph) if p.area>=MIN_AREA and p.intersection(d['wall']).area/p.area<.05]

def split_with_evidence(p,labels,lines,depth=0):
    """Propose separations only with CAD line support AND distinct source labels on each side.
    No use of printed areas. Never claim the extrapolated section is a native CAD boundary.
    """
    labs=hits(p,labels)
    if len(labs)<2 or depth>=6:return [(p,[])]
    candidates=[]; seen=set(); diameter=math.hypot(p.bounds[2]-p.bounds[0],p.bounds[3]-p.bounds[1])+1
    # Candidate directions restricted to actual nearly straight source segments, not arbitrary anchor bisectors.
    for l in lines:
        if l.length<.15 or l.distance(p)>.08:continue
        a=np.array(l.coords[0]); b=np.array(l.coords[-1]); length=np.linalg.norm(b-a)
        if length<.15 or length/l.length<.995:continue
        u=(b-a)/length; angle=math.atan2(u[1],u[0])%math.pi;normal=np.array([-math.sin(angle),math.cos(angle)]); off=float(a@normal);key=(round(angle,2),round(off/.025));
        if key in seen:continue
        seen.add(key)
        axis=LineString([a-u*diameter,b+u*diameter]);inter=axis.intersection(p);segments=[x for x in lineparts(inter) if x.length>.5]
        if not segments:continue
        try:pieces=parts(split(p,axis))
        except ValueError:continue
        if len(pieces)!=2 or min(q.area for q in pieces)<MIN_AREA:continue
        h=[hits(q,labs) for q in pieces]
        if any(not v for v in h) or sum(map(len,h))!=len(labs):continue
        # Support length along divider from near-collinear source edges; perpendicular crossings do not count.
        divider=unary_union([q.boundary for q in pieces]).intersection(axis); divlen=divider.length
        if divlen<.5:continue
        supports=[]
        for s in lines:
            if s.length<.015 or s.distance(divider)>.055:continue
            aa=np.array(s.coords[0]);bb=np.array(s.coords[-1]);vv=bb-aa;nn=np.linalg.norm(vv)
            if nn<.015 or abs(float(vv@normal))/nn>.12:continue
            supports.append(s.buffer(.05,cap_style=2))
        support=divider.intersection(unary_union(supports)).length if supports else 0
        ratio=support/divlen
        if support<.4 or ratio<.35:continue
        # Preserve evidence, rank by actual support not printed area agreement.
        candidates.append((ratio,support,-divlen,pieces,{'kind':'inferred_partition','support_fraction':round(ratio,3),'line':mapping(inter),'label_ids':[x['id'] for x in labs]}))
    if not candidates:return [(p,[])]
    _,_,_,pieces,evidence=max(candidates,key=lambda z:z[:3]);out=[]
    for q in pieces:
        for g,ev in split_with_evidence(q,labs,lines,depth+1):out.append((g,[evidence,*ev]))
    return out

def analyze(path,weights=None,metres_per_unit=None,overrides=None,*,compare_cnn=False):
    d=read_dxf(path,metres_per_unit,overrides);labels=associate_labels(d); base=cad_faces(d); extended=cad_faces(d,.12)
    # Reconstruct threshold hypotheses; include native floor edges in guided divisions.
    splitlines=[*d['floor_lines'],*[x['line'] for x in d['thresholds']]]
    chosen=[]
    for p in base:
        original_hits=hits(p,labels); sub=[p]; closure=[]
        if len(original_hits)>1:
            # Permit a longer threshold only inside already ambiguous faces. Preserve single-label CAD faces.
            ss=[q for q in extended if q.intersection(p).area/q.area>.995 and hits(q,original_hits)]
            covered=unary_union(ss).intersection(p).area/p.area if ss else 0
            ids=[x['id'] for q in ss for x in hits(q,original_hits)]
            if len(ss)>1 and covered>.995 and sorted(ids)==sorted(x['id'] for x in original_hits):
                sub=[max(parts(q.intersection(p)),key=lambda g:g.area) for q in ss];closure=[{'kind':'extended_door_threshold','extension_m':.12,'coverage_fraction':covered}]
        for face in sub:
            for q,ev in split_with_evidence(face,labels,splitlines):
                evidence=closure+ev;chosen.append((q,'cad_partition_hypothesis' if evidence else 'cad_face',evidence))
    # Native vector geometry is authoritative; CNN is optional research comparison only.
    cnn=[]; warning=[]
    if compare_cnn:
        if weights is None:raise ValueError('CNN comparison requires model weights.')
        from web_inference import predict
        items=[('separator','wall',g) for g in d['walls']+d['wall_lines']]+[('opening','threshold',extend(o['line'],.03).buffer(.055,cap_style=2)) for o in d['thresholds']]+[('opening','glazing',p) for p in d['glazing']]
        try:cnn,_,_=predict(items,weights);cnn=[p for p in cnn if p.area>=MIN_AREA]
        except Exception as e:warning.append('CNN comparison unavailable: '+str(e))
    coverage=unary_union([g for g,_,_ in chosen]);suggestions=[]
    # Uncovered floor hatch contours are secondary evidence, not net usable floor area.
    for p in sorted(d['floor_shells'],key=lambda q:-q.area):
        if not hits(p,labels):continue
        if p.intersection(coverage).area/p.area>.10:continue
        chosen.append((p,'floor_hatch_shell',[]));coverage=coverage.union(p)
    # Never promote a raster prediction into selectable CAD room geometry.
    suggestions=list(cnn)
    rooms=[]
    for i,(p,src,ev) in enumerate(chosen):
        h=hits(p,labels); name=h[0]['name'] if len(h)==1 else ' / '.join(l['name'] for l in h) if h else f'Espacio sin etiqueta {i+1}'
        support=max((p.intersection(q).area/p.union(q).area for q in cnn if p.intersects(q)),default=0.)
        rooms.append({'id':f'R{i+1}','name':name,'geometry':mapping(p),'area_m2':p.area,'perimeter_m':p.length,'source':src,'evidence':ev,'label_ids':[l['id'] for l in h],'printed_area_m2':h[0]['printed_area_m2'] if len(h)==1 else None,'cnn_iou':support,'reviewed':False,'flags':(['merged_label_candidates'] if len(h)>1 else ['unlabelled'] if not h else [])+(['inferred_boundary'] if ev or src!='cad_face' else [])})
    for r in rooms:
        if r['printed_area_m2'] and abs(r['area_m2']-r['printed_area_m2'])/r['printed_area_m2']>.05:r['flags'].append('area_annotation_difference_gt_5pct')
    # A source annotation may not correspond to a single valid shape; retain it as unresolved.
    for l in labels:
        l['candidate_ids']=[r['id'] for r in rooms if l['id'] in r['label_ids']]
    result={'metadata':d['metadata'],'labels':labels,'rooms':rooms,'comparison_candidates':{'cad':[mapping(p) for p in base],'cnn':[mapping(p) for p in cnn],'suppressed_cnn':[mapping(p) for p in suggestions]},'drawing':{'walls':[mapping(p) for p in parts(d['wall'])],'wall_lines':[mapping(p) for p in d['wall_lines']],'floor_lines':[mapping(p) for p in d['floor_lines']],'opening_lines':[mapping(p) for p in d['opening_lines']],'thresholds':[{'geometry':mapping(x['line']),'handle':x['handle']} for x in d['thresholds']]},'warnings':['Experimental, all areas require review and scale confirmation.','Open-plan divisions and door thresholds are hypotheses; do not infer physical walls from them.','Printed areas are source annotations, not independently verified measurements.','Fixture and furniture layers excluded from structural room graph; wall heights and openings for paint quantities not determined.',*warning]}
    result['metadata']['source_sha256']=digest(path);result['metadata']['checkpoint_sha256']=digest(weights) if compare_cnn and weights is not None and Path(weights).is_file() else None;result['metadata']['processing_method']='cad_geometry';result['metadata']['cnn_comparison_requested']=compare_cnn;return result

def comparison(result):
    rows=[]
    for l in result['labels']:
        rs=[r for r in result['rooms'] if l['id'] in r['label_ids']];valid=len(rs)==1 and len(rs[0]['label_ids'])==1; r=rs[0] if valid else {}; printed=l['printed_area_m2']; a=r.get('area_m2');
        rows.append({'label_id':l['id'],'room':l['name'],'printed_m2':printed,'candidate_m2':a,'abs_error_pct':100*abs(a-printed)/printed if a is not None and printed else None,'source':r.get('source'),'status':'single_anchor' if valid else 'ambiguous' if rs else 'missing','candidate_ids':','.join(x['id'] for x in rs)})
    return rows
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('dxf');p.add_argument('out');p.add_argument('--compare-cnn',action='store_true');p.add_argument('--weights',default=str(Path(__file__).with_name('best_geometry.pt')));p.add_argument('--metres-per-unit',type=float);p.add_argument('--roles',help='JSON layer-to-role mapping');a=p.parse_args();res=analyze(a.dxf,a.weights,a.metres_per_unit,json.loads(Path(a.roles).read_text()) if a.roles else None,compare_cnn=a.compare_cnn);Path(a.out).write_text(json.dumps(res,ensure_ascii=False));print(json.dumps(comparison(res),ensure_ascii=False,indent=2))
