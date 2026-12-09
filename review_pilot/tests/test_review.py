import json,sys,unittest,os
from pathlib import Path
from shapely.geometry import box,Polygon,mapping,shape
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from engine import layer_role,associate_labels,parse_area,comparison,analyze
from editor import apply_edit

def r(i,g):return {'id':i,'name':i,'geometry':mapping(g),'source':'cad_face','area_m2':g.area,'perimeter_m':g.length,'label_ids':[],'reviewed':False,'evidence':[],'flags':[]}
def proj(*rooms):return {'rooms':list(rooms),'labels':[],'metadata':{},'drawing':{},'scale_confirmed':False}
class TestReview(unittest.TestCase):
 def test_annotation_frames_and_nearest_ties_keep_drawing_order(self):
  def text(handle, value, x, y=0):
   return {'handle':handle, 'text':value, 'point':[x,y]}

  annotations = [
   text('a','4 m²',0), text('b','3,5 m2',1),
   text('tie','Sala',.5), text('framed','Principal',-1,.2),
   text('next','Baño',1,.1), text('cutoff','Fuera',-.85),
  ]
  result = associate_labels({'texts':annotations, 'label_boxes':[]})
  self.assertEqual([l['source_handles'] for l in result], [['a','tie'], ['b','next']])
  self.assertEqual(result[1]['printed_area_m2'],3.5)
  # A frame can include a distant fragment. The smallest covering frame wins.
  result = associate_labels({'texts':annotations, 'label_boxes':[box(-2,-1,2,1),box(-1.1,-.1,.1,.3)]})
  self.assertEqual(result[0]['source_handles'], ['a','framed','cutoff','tie'])
  self.assertEqual(result[0]['association'], 'annotation_frame')
  self.assertEqual(result[1]['name'], 'Baño')

 def test_annotation_name_only_and_area_only(self):
  name = {'handle':'n', 'text':'Sala', 'point':[0,0]}
  anchor = {'handle':'a', 'text':'2 m2', 'point':[0,0]}
  self.assertEqual(associate_labels({'texts':[name], 'label_boxes':[]})[0]['association'], 'name_only')
  self.assertEqual(associate_labels({'texts':[anchor], 'label_boxes':[]})[0]['association'], 'area_only')

 def test_roles(self):
  self.assertEqual(layer_role('A-WALL-PATT'),'wall');self.assertEqual(layer_role('I-FURN'),'ignored');self.assertEqual(layer_role('A-ANNO-DIMS'),'ignored');self.assertEqual(layer_role('A-AREA-IDEN'),'label');self.assertEqual(layer_role('A-DOOR'),'opening');self.assertEqual(layer_role('muro'),'wall');self.assertEqual(layer_role('0'),'unknown')
 def test_area_parse(self):
  self.assertEqual(parse_area('4,52 m²'),4.52);self.assertEqual(parse_area('4.52 m2'),4.52);self.assertIsNone(parse_area('Baño completo'))
 def test_split_merge_conserve(self):
  p=proj(r('a',box(0,0,6,4)));p,ids=apply_edit(p,{'type':'split','id':'a','points':[(3,-1),(3,5)]});self.assertEqual(len(ids),2);self.assertAlmostEqual(sum(r['area_m2'] for r in p['rooms']),24);p,ids=apply_edit(p,{'type':'merge','ids':ids});self.assertEqual(len(p['rooms']),1);self.assertAlmostEqual(p['rooms'][0]['area_m2'],24)
 def test_invalid_split(self):
  with self.assertRaises(ValueError):apply_edit(proj(r('a',box(0,0,6,4))),{'type':'split','id':'a','points':[(1,1),(2,2)]})
 def test_merge_disjoint(self):
  with self.assertRaises(ValueError):apply_edit(proj(r('a',box(0,0,2,2)),r('b',box(4,0,6,2))),{'type':'merge','ids':['a','b']})
 def test_scale_review(self):
  p=proj(r('a',box(0,0,2,2)))
  with self.assertRaises(ValueError):apply_edit(p,{'type':'review','id':'a','reviewed':True})
  p,_=apply_edit(p,{'type':'confirm_scale','confirmed':True});p,_=apply_edit(p,{'type':'review','id':'a','reviewed':True});self.assertTrue(p['rooms'][0]['reviewed']);p,_=apply_edit(p,{'type':'confirm_scale','confirmed':False});self.assertFalse(p['rooms'][0]['reviewed'])
 def test_vertex(self):
  p=proj(r('a',Polygon([(0,0),(2,0),(2,2),(0,2)])));p,_=apply_edit(p,{'type':'vertex','id':'a','index':1,'point':[3,0]});self.assertAlmostEqual(p['rooms'][0]['area_m2'],5);self.assertFalse(p['rooms'][0]['reviewed'])
  with self.assertRaises(ValueError):apply_edit(p,{'type':'vertex','id':'a','index':1,'point':[1,3]})
 def test_holes(self):
  g=Polygon([(0,0),(6,0),(6,4),(0,4)], [[(1,1),(2,1),(2,2),(1,2)]]);p=proj(r('a',g));p,_=apply_edit(p,{'type':'vertex','id':'a','ring':0,'index':1,'point':[7,0]});self.assertEqual(len(shape(p['rooms'][0]['geometry']).interiors),1);self.assertAlmostEqual(p['rooms'][0]['area_m2'],25)
 def test_overlap(self):
  p=proj(r('a',box(0,0,2,2)));self.assertRaises(ValueError,apply_edit,p,{'type':'draw','points':[(1,1),(3,1),(3,3),(1,3)]})
 def test_manual_add_remove(self):
  p=proj();p,ids=apply_edit(p,{'type':'draw','points':[(0,0),(2,0),(2,2),(0,2)]});self.assertAlmostEqual(p['rooms'][0]['area_m2'],4);p,_=apply_edit(p,{'type':'rename','id':ids[0],'name':'Kitchen'});self.assertEqual(p['rooms'][0]['name'],'Kitchen');p,_=apply_edit(p,{'type':'delete','id':ids[0]});self.assertFalse(p['rooms'])
 @unittest.skipUnless(os.getenv('REAL_PROJECT'),'Private DXF result not bundled')
 def test_real_case(self):
  p=json.loads(Path(os.environ['REAL_PROJECT']).read_text());rows=comparison(p);self.assertEqual(len(rows),14);self.assertEqual(sum(x['status']=='single_anchor' for x in rows),12);self.assertEqual(sum(x['abs_error_pct'] is not None and x['abs_error_pct']<=5 for x in rows),10);bath=next(x for x in rows if x['room']=='Baño completo');self.assertAlmostEqual(bath['candidate_m2'],4.411243775862066);self.assertTrue(any(x['room']=='Dormitorio principal' for x in rows));combined=next(x for x in p['rooms'] if 'Recibidor / Pasillo'==x['name']);g=shape(combined['geometry']);p2,ids=apply_edit(p,{'type':'split','id':combined['id'],'points':[(9,g.bounds[1]-1),(9,g.bounds[3]+1)]});self.assertAlmostEqual(sum(x['area_m2'] for x in p2['rooms'] if x['id'] in ids),g.area);self.assertEqual(set(x['name'] for x in p2['rooms'] if x['id'] in ids),{'Recibidor','Pasillo'})
if __name__=='__main__':unittest.main()
