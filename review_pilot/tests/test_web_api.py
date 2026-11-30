"""HTTP guards and static delivery: no private files required."""
import unittest
from fastapi.testclient import TestClient
from web_server import app, LIMIT_EDIT
class WebTests(unittest.TestCase):
    def setUp(self):self.c=TestClient(app)
    def test_frontend(self):
        r=self.c.get('/');self.assertEqual(r.status_code,200);self.assertIn('id="qty-panel"',r.text);self.assertEqual(r.headers.get('cache-control'),'no-store');self.assertEqual(self.c.get('/quantity.js').status_code,200);self.assertEqual(self.c.get('/quantities-ui.js').status_code,200)
    def test_reject_cross_origin(self):self.assertEqual(self.c.post('/api/edit',headers={'Origin':'https://example.org'},json={}).status_code,403)
    def test_reject_non_dxf(self):self.assertEqual(self.c.post('/api/analyze',files={'file':('foo.dwg',b'test')}).status_code,400)
    def test_request_limit(self):self.assertEqual(self.c.post('/api/edit',content=b'x'*(LIMIT_EDIT+1)).status_code,413)
    def test_edit_validation(self):self.assertEqual(self.c.post('/api/edit',json={}).status_code,400)
    def test_private_assets_not_served(self):
        for name in ('/best_geometry.pt','/best_geometry.onnx','/request.json','/docs'):self.assertEqual(self.c.get(name).status_code,404)
if __name__=='__main__':unittest.main()
