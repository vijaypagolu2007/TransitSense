"""Python-only static UI contract; real rendered tests are optional browser gates."""
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]
WEB=ROOT/'transitsense'/'web'


class PointUIContract(unittest.TestCase):
    def setUp(self):
        self.js=(WEB/'app.js').read_text(encoding='utf-8')
        self.html=(WEB/'index.html').read_text(encoding='utf-8')
        self.css=(WEB/'style.css').read_text(encoding='utf-8')

    def test_one_explicit_mode_separate_typed_local_lookup(self):
        self.assertEqual(self.html.count('value="auto_point_bus"'),1)
        self.assertIn('Bus + walk · delay tests', self.html)
        self.assertIn('value="recommend" selected', self.html)
        self.assertNotIn('id="pick-origin"', self.html)
        self.assertNotIn('id="pick-destination"', self.html)
        self.assertEqual(self.js.count('api("point-catalog",'),1)
        self.assertIn('if(kind==="catalog")',self.js)
        self.assertIn('["public_place","indexed_bus_stop"]',self.js)

    def test_new_plan_no_live_save_or_remember_and_guard_stale_scope(self):
        block=self.js.split('function planInputs(',1)[1].split('function canRemember(',1)[0]
        auto=block.split('if(isAutoPoint())return ',1)[1].split(';',1)[0]
        self.assertIn('endpoint:"auto-point-bus"',auto)
        self.assertIn('allow_transfer:busTransferEnabled()',auto)
        self.assertNotIn('live:',auto)
        self.assertNotIn('remember:',auto)
        self.assertIn('if(isAutoPoint())return false;',self.js)
        self.assertIn('Automatic place-to-place routes cannot be saved yet.',self.js)
        self.assertIn('scopeVersion!==app.scopeVersion',self.js)
        self.assertIn('JSON.stringify(current.payload)!==JSON.stringify(req.payload)',self.js)

    def test_exact_stop_has_label_without_path_and_status_not_pointer_blocking(self):
        self.assertIn('walk.type==="exact_indexed_stop"',self.js)
        self.assertIn('No walking path claimed',self.js)
        self.assertIn('.toast-region,.toast{pointer-events:none}',self.css)
        self.assertIn('role="status"',self.html)
        self.assertIn('role="alert"',self.html)


if __name__=='__main__':unittest.main()
