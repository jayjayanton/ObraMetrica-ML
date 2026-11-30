import re, unicodedata, hashlib
import numpy as np
from shapely.geometry import Polygon
from shapely import make_valid
CLASSES = ('background','kitchen','living','dining','living_dining','bathroom','bedroom','room_unspecified','circulation','laundry','storage','balcony','stairs','garage','other')
IGNORE = 255
SPANISH = dict(zip(CLASSES, ('Fondo','Cocina','Sala','Comedor','Sala-comedor','Baño','Dormitorio','Habitación sin especificar','Circulación','Lavandería','Bodega','Balcón / terraza','Escalera','Garaje','Otro ambiente')))
ALIASES = {
 'kitchen': ['KITCHEN','COCINA','COC','KUECHE'],
 'living': ['LIVING_ROOM','LIVING','SALA','SALA_DE_ESTAR','ESTAR'],
 'dining': ['DINING_ROOM','DINING','COMEDOR'],
 'living_dining': ['LIVING_DINING','LIVING_DINING_ROOM','SALA_COMEDOR','LIVING_ROOM_DINING_ROOM','DINING_LIVING_ROOM'],
 'bathroom': ['BATHROOM','BATH','WC','TOILET','BAÑO','BANO','SSHH','SS_HH','BAÑO_SOCIAL','SERVICIO_HIGIENICO'],
 'bedroom': ['BEDROOM','SLEEPING_ROOM','DORMITORIO','DORM','HABITACION_MASTER','DORMITORIO_PRINCIPAL'],
 'room_unspecified': ['ROOM','HABITACION','AMBIENTE'],
 'circulation': ['CORRIDOR','HALLWAY','HALL','ENTRANCE','FOYER','PASILLO','CIRCULACION','VESTIBULO'],
 'laundry': ['LAUNDRY','LAUNDRY_ROOM','LAVANDERIA','CUARTO_DE_LAVADO'],
 'storage': ['STORAGE','STORAGE_ROOM','REDUIT','CELLAR','BODEGA','DEPOSITO','DESPENSA'],
 'balcony': ['BALCONY','TERRACE','LOGGIA','BALCON','TERRAZA'],
 'stairs': ['STAIRS','STAIRCASE','ESCALERA','ESCALERAS'],
 'garage': ['GARAGE','PARKING','PARKING_SPACE','GARAJE','PARQUEADERO'],
 'other': ['OFFICE','OFFICE_ROOM','STUDIO','WINTERGARDEN','OFFICE_SPACE','ESTUDIO','OFICINA','TECHNICAL_ROOM']}
def norm(text):
    text = unicodedata.normalize('NFKD',str(text)).encode('ascii','ignore').decode().upper()
    return re.sub(r'[^A-Z0-9]+','_',text).strip('_')
LOOKUP = {norm(alias): CLASSES.index(c) for c, aliases in ALIASES.items() for alias in aliases}
def class_id(text):
    x=norm(text)
    if x in LOOKUP:return LOOKUP[x]
    # Explicit numbered room labels only; no guess from arbitrary annotations.
    x=re.sub(r'_\d+$','',x)
    return LOOKUP.get(x,IGNORE)
def split_site(site):
    # Stable across separate dataset preparation commands; never split repeated plans within a site.
    n=int(hashlib.sha256(('obraml-v1:'+str(site)).encode()).hexdigest()[:8],16)/2**32
    return 'train' if n<.70 else 'val' if n<.85 else 'test'
FEATURES=('area','perimeter','compactness','aspect_ratio','rectangularity','holes')
def geometry_features(poly):
    a,p=poly.area,poly.length
    if a<=0 or p<=0:raise ValueError('degenerate polygon')
    rr=poly.minimum_rotated_rectangle
    pts=list(rr.exterior.coords) if rr.geom_type=='Polygon' else []
    lengths=[np.linalg.norm(np.subtract(pts[i],pts[i+1])) for i in range(len(pts)-1)]
    ratio=max(lengths)/max(min(lengths),1e-6) if lengths else 1.
    return [float(a),float(p),float(4*np.pi*a/p**2),float(ratio),float(a/max(rr.area,1e-9)),float(len(poly.interiors))]
def polygons(g):
    if g.is_empty:return []
    if not g.is_valid:g=make_valid(g)
    if g.geom_type=='Polygon':return [g] if g.area>0 else []
    if hasattr(g,'geoms'):return [p for part in g.geoms for p in polygons(part)]
    return []
