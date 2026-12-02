"""HTTP guards and static delivery: no private files required."""
import asyncio, hashlib, os, signal, subprocess, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient
from fastapi import HTTPException
import web_server
from web_server import app, LIMIT_EDIT
from dwg_conversion import cad_install_dir, converter_available
class WebTests(unittest.TestCase):
    def setUp(self):
        web_server.recent.clear();web_server.recent_edits.clear()
        self.c=TestClient(app)
    def test_frontend(self):
        r=self.c.get('/');self.assertEqual(r.status_code,200);self.assertIn('id="qty-panel"',r.text);self.assertEqual(r.headers.get('cache-control'),'no-store');self.assertEqual(self.c.get('/quantity.js').status_code,200);self.assertEqual(self.c.get('/quantities-ui.js').status_code,200)
    def test_reject_cross_origin(self):self.assertEqual(self.c.post('/api/edit',headers={'Origin':'https://example.org'},json={}).status_code,403)
    def test_reject_unsupported_extension(self):self.assertEqual(self.c.post('/api/analyze',files={'file':('foo.pdf',b'test')}).status_code,400)
    def test_reject_invalid_dwg_signature_before_worker(self):
        with patch.object(web_server,'work',new_callable=AsyncMock) as work:
            for content in (b'not a DWG',b'AC10',b'AC10zz'):
                with self.subTest(content=content):
                    self.assertEqual(self.c.post('/api/analyze',files={'file':('foo.dwg',content)}).status_code,400)
            work.assert_not_called()
    def test_missing_converter_reports_service_unavailable(self):
        with patch.object(web_server,'converter_available',return_value=False):
            r=self.c.post('/api/analyze',files={'file':('foo.dwg',b'AC1015 drawing')})
            self.assertEqual(r.status_code,503)
            self.assertIn('temporarily unavailable',r.json()['detail'])
            health=self.c.get('/api/health').json()
            self.assertEqual(health['dwg_conversion'],'unavailable')
            self.assertEqual(health['supported_formats'],['dxf'])
    def test_request_limit(self):self.assertEqual(self.c.post('/api/edit',content=b'x'*(LIMIT_EDIT+1)).status_code,413)
    def test_edit_validation(self):self.assertEqual(self.c.post('/api/edit',json={}).status_code,400)
    def test_private_assets_not_served(self):
        for name in ('/best_geometry.pt','/best_geometry.onnx','/request.json','/docs'):self.assertEqual(self.c.get(name).status_code,404)
    @unittest.skipUnless(os.name=='posix','Process groups are POSIX-specific')
    def test_timeout_kills_native_process_group_and_cleans_request_files(self):
        child=SimpleNamespace(pid=987654321,returncode=None)
        async def wait():child.returncode=-signal.SIGKILL;return child.returncode
        child.wait=wait
        async def timeout(awaitable,timeout):
            awaitable.close()
            raise asyncio.TimeoutError()
        with patch.object(web_server.asyncio,'create_subprocess_exec',new_callable=AsyncMock,return_value=child) as spawn:
            with patch.object(web_server.asyncio,'wait_for',new=timeout):
                with patch.object(web_server.os,'killpg') as kill:
                    with self.assertRaises(HTTPException) as error:
                        asyncio.run(web_server.work({'mode':'analyze','filename':'test.dwg','source_format':'dwg','factor':None,'roles':{}},b'AC1015'))
        self.assertEqual(error.exception.status_code,504)
        kill.assert_called_once_with(child.pid,signal.SIGKILL)
        directory=Path(spawn.call_args.args[2])
        self.assertEqual(spawn.call_args.kwargs['env']['TMPDIR'],str(directory))
        self.assertTrue(spawn.call_args.kwargs['start_new_session'])
        self.assertFalse(directory.exists())


@unittest.skipUnless(converter_available() and (cad_install_dir()/'bin/dxf2dwg').is_file(),
                     'Build native LibreDWG before running the DWG endpoint integration tests')
class NativeDrawingUploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ezdxf
        cls.temporary=tempfile.TemporaryDirectory()
        directory=Path(cls.temporary.name)
        dxf=directory/'two_rooms.dxf';dwg=directory/'two_rooms.dwg'
        doc=ezdxf.new('R2000',units=6);doc.layers.new('A-WALL');m=doc.modelspace()
        m.add_lwpolyline([(0,0),(6,0),(6,4),(0,4)],close=True,dxfattribs={'layer':'A-WALL'})
        m.add_line((3,0),(3,4),dxfattribs={'layer':'A-WALL'});doc.saveas(dxf)
        subprocess.run([str(cad_install_dir()/'bin/dxf2dwg'),'-o',str(dwg),str(dxf)],
                       check=True,timeout=45,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        cls.dxf=dxf.read_bytes();cls.dwg=dwg.read_bytes()
    @classmethod
    def tearDownClass(cls):cls.temporary.cleanup()
    def setUp(self):
        web_server.recent.clear();web_server.recent_edits.clear()
        self.c=TestClient(app)
    def check_geometry(self,result):
        faces=[r for r in result['rooms'] if r['source']=='cad_face']
        self.assertEqual(len(faces),2)
        for room in faces:self.assertAlmostEqual(room['area_m2'],12)
        self.assertFalse(result['scale_confirmed'])
        self.assertFalse(any(room['reviewed'] for room in result['rooms']))
        self.assertEqual(result['metadata']['processing_method'],'cad_geometry')
        self.assertEqual(result['comparison_candidates']['cnn'],[])
    def test_direct_dwg_multipart_upload_runs_native_worker(self):
        response=self.c.post('/api/analyze',headers={'Origin':'https://jayjayanton.github.io'},
                             files={'file':('two_rooms.DWG',self.dwg,'application/octet-stream')})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers.get('access-control-allow-origin'),'https://jayjayanton.github.io')
        result=response.json();self.check_geometry(result)
        self.assertEqual(result['metadata']['source'],'two_rooms.DWG')
        self.assertEqual(result['metadata']['source_format'],'dwg')
        self.assertEqual(result['metadata']['source_sha256'],hashlib.sha256(self.dwg).hexdigest())
        self.assertEqual(result['metadata']['converted_format'],'dxf')
        self.assertNotEqual(result['metadata']['source_sha256'],result['metadata']['converted_sha256'])
        self.assertEqual(self.c.get('/api/health').json()['supported_formats'],['dxf','dwg'])
    def test_dxf_upload_preserves_geometry_and_source(self):
        response=self.c.post('/api/analyze',files={'file':('two_rooms.dxf',self.dxf,'application/dxf')})
        self.assertEqual(response.status_code,200,response.text)
        result=response.json();self.check_geometry(result)
        self.assertEqual(result['metadata']['source_format'],'dxf')
        self.assertEqual(result['metadata']['source_sha256'],hashlib.sha256(self.dxf).hexdigest())
    def test_corrupt_dwg_fails_safely_and_cleans_request_directory(self):
        original=tempfile.TemporaryDirectory;directories=[]
        def temporary(*args,**kwargs):
            result=original(*args,**kwargs);directories.append(Path(result.name));return result
        with patch.object(web_server.tempfile,'TemporaryDirectory',side_effect=temporary):
            response=self.c.post('/api/analyze',files={'file':('broken-plan.dwg',b'AC1015'+b'\0'*30)})
        self.assertEqual(response.status_code,422,response.text)
        self.assertNotIn('broken-plan.dwg',response.text)
        self.assertNotIn('obra-review-',response.text)
        self.assertTrue(directories)
        self.assertTrue(all(not path.exists() for path in directories))
if __name__=='__main__':unittest.main()
