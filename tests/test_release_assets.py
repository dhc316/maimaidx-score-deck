import hashlib,importlib.util,json,os,subprocess,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'app'),str(ROOT/'engine/SDGB-official-integration'),str(ROOT/'engine/SDGB-normal-play-adapter')]
import bridge_assets as bridge
import normal_play_core as core

class ReleaseAssets(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.home=Path(self.temp.name);self.engine=self.home/'integration';self.engine.mkdir();self.source=self.engine/'PlayerQrBridge.cs';self.source.write_text('synthetic bridge source');self.patch=patch.object(bridge,'ROOT',self.engine);self.patch.start()
    def tearDown(self):self.patch.stop();self.temp.cleanup()
    def bundle(self):
        folder=self.home/'bridge';folder.mkdir();p=folder/'PlayerQrBridge.exe';p.write_bytes(b'MZ synthetic prebuilt helper, no credentials');meta=dict(source_sha256=bridge.digest(self.source),executable_sha256=bridge.digest(p),architecture='x64');(folder/'manifest.json').write_text(json.dumps(meta));return p
    def test_cold_release_prepares_without_any_compiler(self):
        bundled=self.bundle()
        with patch.object(bridge,'compile_bridge',side_effect=AssertionError('No compiler on user machine')):p=bridge.prepare_executable()
        self.assertEqual(p.read_bytes(),bundled.read_bytes());self.assertEqual((p.parent/'PlayerQrBridge.source-sha256').read_text(),bridge.digest(self.source))
    def test_warm_cache_needs_no_copy_or_compile(self):
        self.bundle();p=bridge.prepare_executable()
        with patch.object(bridge.shutil,'copy2',side_effect=AssertionError('Cache should be reused')),patch.object(bridge,'compile_bridge',side_effect=AssertionError('No compiler')):self.assertEqual(bridge.prepare_executable(),p)
    def test_corrupt_cache_is_replaced_from_prebuilt(self):
        packaged=self.bundle();p=bridge.prepare_executable();p.write_bytes(b'changed')
        with patch.object(bridge,'compile_bridge',side_effect=AssertionError('No compiler')):bridge.prepare_executable()
        self.assertEqual(p.read_bytes(),packaged.read_bytes())
    def test_missing_prebuilt_frozen_release_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'预编译'):bridge.bundled_bridge(required=True)
    def test_changed_bundle_source_is_rejected(self):
        self.bundle();self.source.write_text('changed source')
        with self.assertRaisesRegex(ValueError,'不匹配'):bridge.bundled_bridge(required=True)
    def test_changed_prebuilt_binary_is_rejected(self):
        p=self.bundle();p.write_bytes(b'changed binary')
        with self.assertRaises(ValueError):bridge.bundled_bridge(required=True)
    def test_source_compiler_uses_temporary_output(self):
        compiler=self.home/'compiler.exe';compiler.write_bytes(b'fixture');dest=self.engine/'stage/PlayerQrBridge.exe';seen=[]
        def run(cmd,**kw):
            output=Path(next(arg[5:] for arg in cmd if arg.startswith('/out:')));seen.append(output);self.assertNotEqual(output.parent,dest.parent);output.write_bytes(b'MZ synthetic test output');return subprocess.CompletedProcess(cmd,0,'','')
        with patch.object(bridge.Path,'is_file',autospec=True,side_effect=lambda p:True if p.name=='csc.exe' else p.exists()),patch.object(bridge.subprocess,'run',side_effect=run),patch.object(bridge,'probe_bridge',return_value={}):bridge.compile_bridge(self.source,dest)
        self.assertTrue(dest.is_file());self.assertFalse(seen[0].exists())
    def test_compile_failure_does_not_install_partial_program(self):
        dest=self.engine/'stage/PlayerQrBridge.exe'
        with patch.object(bridge.Path,'is_file',return_value=True),patch.object(bridge.subprocess,'run',return_value=subprocess.CompletedProcess([],1,'compile denied','')):
            with self.assertRaisesRegex(ValueError,'临时构建失败'):bridge.compile_bridge(self.source,dest)
        self.assertFalse(dest.exists())
    def test_schema_missing_fails_before_authentication(self):
        with patch.object(core,'ROOT',self.home):
            with self.assertRaisesRegex(ValueError,'结构文件'):core.load_playlog_schema()
    def test_schema_types_only(self):
        schema=json.loads((ROOT/'engine/SDGB-normal-play-adapter/user-playlog-schema.json').read_text());self.assertEqual(len(schema),110);self.assertEqual(set(schema.values()),{'int','str','bool'});self.assertEqual(len(core.load_playlog_schema()),110)
    def test_bad_schema_type_rejected(self):
        schema=json.loads((ROOT/'engine/SDGB-normal-play-adapter/user-playlog-schema.json').read_text());schema['userId']='invalid';(self.home/'user-playlog-schema.json').write_text(json.dumps(schema))
        with patch.object(core,'ROOT',self.home):
            with self.assertRaises(ValueError):core.load_playlog_schema()
    def test_preflight_checks_schema_before_any_job_or_login(self):
        import round_transfer
        with patch.object(core,'load_playlog_schema',side_effect=ValueError('missing static schema')):
            with self.assertRaisesRegex(ValueError,'missing static schema'):round_transfer.require_ready(None)
    def test_packager_declares_both_static_fixes(self):
        text=(ROOT/'tools/package_release.py').read_text(encoding='utf8')
        for file in ('user-playlog-schema.json','engine/bridge/PlayerQrBridge.exe','engine/bridge/manifest.json'):self.assertIn(file,text)

if __name__=='__main__':unittest.main()
