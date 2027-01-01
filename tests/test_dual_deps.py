import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / 'app'
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import runtime as rt
from service import DeskService


class DualModeDepsTests(unittest.TestCase):
    def setUp(self):
        self._orig_home = rt.HOME
        self._orig_deps = rt.BUNDLED_DEPS
        self._orig_config = dict(rt.CONFIG)
        self._orig_env = os.environ.get('SDGB_GAME_PACKAGE')

    def tearDown(self):
        rt.HOME = self._orig_home
        rt.BUNDLED_DEPS = self._orig_deps
        rt.CONFIG = dict(self._orig_config)
        if self._orig_env is None:
            os.environ.pop('SDGB_GAME_PACKAGE', None)
        else:
            os.environ['SDGB_GAME_PACKAGE'] = self._orig_env

    def _prepare_home(self, tmp: Path, populate_deps: bool):
        (tmp / 'release.json').write_text(
            '{"product":"maimai-cn-dhcToolkit","version":"2.0.0","program_folder":"."}',
            encoding='utf-8',
        )
        deps = tmp / 'sdgb-deps'
        deps.mkdir(parents=True, exist_ok=True)
        (deps / '请将SDGB依赖文件放到这里.txt').write_text('placeholder', encoding='utf-8')
        if populate_deps:
            (deps / 'config_common.json').write_text('{}', encoding='utf-8')
            dll = deps / 'Sinmai_Data/Managed/Assembly-CSharp.dll'
            dll.parent.mkdir(parents=True, exist_ok=True)
            dll.write_bytes(b'fake-dll')
        rt.HOME = tmp
        rt.BUNDLED_DEPS = deps
        return deps

    def test_empty_bundled_deps_leaves_game_package_blank(self):
        with tempfile.TemporaryDirectory() as td:
            self._prepare_home(Path(td), populate_deps=False)
            cfg = rt.configure()
            self.assertEqual(cfg['game_package'], '')
            self.assertFalse((Path(td) / 'studio.json').exists())

    def test_populated_bundled_deps_auto_detected_without_studio_json(self):
        with tempfile.TemporaryDirectory() as td:
            deps = self._prepare_home(Path(td), populate_deps=True)
            cfg = rt.configure()
            self.assertEqual(cfg['game_package'], str(deps.resolve()))
            self.assertEqual(os.environ['SDGB_GAME_PACKAGE'], str(deps.resolve()))
            self.assertFalse((Path(td) / 'studio.json').exists())

    def test_explicit_external_package_takes_precedence_and_switch_back_works(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            deps = self._prepare_home(base, populate_deps=True)
            ext = base / 'external-pkg'
            (ext / 'Sinmai_Data/Managed').mkdir(parents=True)
            (ext / 'config_common.json').write_text('{}', encoding='utf-8')
            (ext / 'Sinmai_Data/Managed/Assembly-CSharp.dll').write_bytes(b'ext')
            (base / 'studio.json').write_text(
                f'{{"game_package": "{ext.resolve().as_posix()}"}}',
                encoding='utf-8',
            )
            cfg = rt.configure()
            self.assertEqual(Path(cfg['game_package']).resolve(), ext.resolve())
            rt.CONFIG = dict(cfg)
            svc = DeskService()
            switched = svc.use_bundled_deps()
            self.assertEqual(Path(switched).resolve(), deps.resolve())
            self.assertEqual(Path(svc.config['game_package']).resolve(), deps.resolve())


if __name__ == '__main__':
    unittest.main()
