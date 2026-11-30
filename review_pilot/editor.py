"""Geometry editing and measurement; stateless, local/trusted users only."""
import copy, math, uuid
from shapely.geometry import shape, mapping, Polygon, Point, LineString
from shapely.ops import split, unary_union
from engine import hits, parts

def new_id():return 'U'+uuid.uuid4().hex[:10]
def checked(g):
    if g.geom_type!='Polygon' or not g.is_valid or g.is_empty or not math.isfinite(g.area) or g.area<.01:raise ValueError('A room must be one valid, non-self-intersecting polygon of at least 0.01 m².')
    if sum(len(r.coords) for r in [g.exterior,*g.interiors])>5000:raise ValueError('Polygon is too complex.')
    return g

def refresh(r,g,labels,rename=False):
    checked(g); h=hits(g,labels);r.update(geometry=mapping(g),area_m2=g.area,perimeter_m=g.length,label_ids=[l['id'] for l in h],printed_area_m2=h[0]['printed_area_m2'] if len(h)==1 else None,reviewed=False)
    if rename:r['name']=' / '.join(l['name'] for l in h) if h else 'Espacio editado'
    r['flags']=['user_edited']+(['merged_label_candidates'] if len(h)>1 else ['unlabelled'] if not h else [])
    if r['printed_area_m2'] and abs(g.area-r['printed_area_m2'])/r['printed_area_m2']>.05:r['flags'].append('area_annotation_difference_gt_5pct')
    return r

def apply_edit(project,op):
    p=copy.deepcopy(project);rooms=p['rooms'];labels=p.get('labels',[]); typ=op['type']; by={r['id']:r for r in rooms}
    if len(rooms)>1000:raise ValueError('Too many rooms')
    def get(i):
        if i not in by:raise ValueError('Room no longer exists')
        return by[i]
    def geo(r):return checked(shape(r['geometry']))
    def check_overlap(g,exclude):
        for r in rooms:
            if r['id'] not in exclude and g.intersection(geo(r)).area>.002:raise ValueError(f'Correction overlaps {r["name"]}. Adjust or merge the affected boundaries first.')
    def add(g,parent=None):
        r={'id':new_id(),'name':'Espacio editado','source':'user_geometry','cnn_iou':None,'evidence':[{'kind':'manual_edit','operation':typ,'parent_ids':parent or []}]}; return refresh(r,g,labels,True)
    selected=[]
    if typ=='confirm_scale':
        p['scale_confirmed']=bool(op.get('confirmed')); 
        if not p['scale_confirmed']:
            for r in rooms:r['reviewed']=False
    elif typ=='rename':
        r=get(op['id']);name=str(op['name']).strip()
        if not name or len(name)>120:raise ValueError('Enter a name of 1–120 characters.')
        r['name']=name;r['reviewed']=False;selected=[r['id']]
    elif typ=='review':
        r=get(op['id']);g=geo(r)
        if op.get('reviewed'):
            if not p.get('scale_confirmed'):raise ValueError('Confirm CAD drawing units before approving measurements.')
            if len(r.get('label_ids',[]))>1 and not op.get('accept_combined'):raise ValueError('This region contains multiple printed labels. Split it or explicitly accept the combined space.')
            check_overlap(g,{r['id']})
        r['reviewed']=bool(op.get('reviewed'));selected=[r['id']]
    elif typ=='delete':
        r=get(op['id']);rooms.remove(r)
    elif typ=='split':
        r=get(op['id']);g=geo(r);a,b=op['points']; line=LineString([a,b])
        if not line.is_valid or line.length<.01:raise ValueError('Draw a cut across the room.')
        ps=parts(split(g,line));
        if len(ps)!=2 or abs(sum(x.area for x in ps)-g.area)>1e-7:raise ValueError('Cut must pass fully across one room and produce exactly two polygons.')
        for q in ps:checked(q);check_overlap(q,{r['id']})
        new=[add(q,[r['id']]) for q in ps];rooms.remove(r);rooms.extend(new);selected=[x['id'] for x in new]
    elif typ=='merge':
        ids=list(dict.fromkeys(op.get('ids',[])))
        if len(ids)<2:raise ValueError('Select at least two adjoining spaces.')
        rs=[get(i) for i in ids];g=checked(unary_union([geo(r) for r in rs]));check_overlap(g,set(ids));new=add(g,ids)
        for r in rs:rooms.remove(r)
        rooms.append(new);selected=[new['id']]
    elif typ=='vertex':
        r=get(op['id']);g=geo(r);rings=[list(g.exterior.coords)[:-1],*[list(h.coords)[:-1] for h in g.interiors]];ring=int(op.get('ring',0));idx=int(op['index']);x,y=map(float,op['point'])
        if not math.isfinite(x) or not math.isfinite(y):raise ValueError('Invalid coordinate')
        if ring<0 or ring>=len(rings) or idx<0 or idx>=len(rings[ring]):raise ValueError('Vertex not found')
        rings[ring][idx]=(x,y);g=checked(Polygon(rings[0],rings[1:]));check_overlap(g,{r['id']});r=refresh(r,g,labels);r['source']='user_geometry';r['evidence'].append({'kind':'manual_edit','operation':'vertex','ring':ring,'index':idx});r['cnn_iou']=None;selected=[r['id']]
    elif typ=='draw':
        g=checked(Polygon(op['points']));check_overlap(g,set());r=add(g);rooms.append(r);selected=[r['id']]
    else:raise ValueError('Unknown edit operation')
    for l in labels:l['candidate_ids']=[r['id'] for r in rooms if l['id'] in r.get('label_ids',[])]
    p.setdefault('edit_history',[]).append({'operation':typ,'affected':op.get('ids',[op.get('id')] if op.get('id') else []),'result_ids':selected});return p,selected
