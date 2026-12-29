"""Static accessibility and opt-in contracts for hypothetical schedule UI."""
from pathlib import Path
import re,unittest
ROOT=Path(__file__).resolve().parents[1]/'transitsense'/'web'
APP=(ROOT/'app.js').read_text(encoding='utf-8')
HTML=(ROOT/'index.html').read_text(encoding='utf-8')
CSS=(ROOT/'style.css').read_text(encoding='utf-8')
class StressUIContract(unittest.TestCase):
    def test_native_controls_disabled_and_named_regions(self):
        for ident in ('point-stress-check','walk-transfer-stress','auto-profile-stress'):
            self.assertRegex(HTML,rf'<button id="{ident}" type="button"[^>]*disabled>Check hypothetical delays</button>')
        for ident in ('point-stress-output','walk-transfer-stress-output','auto-profile-stress-output'):
            self.assertRegex(HTML,rf'id="{ident}"[^>]*role="region" aria-label="Hypothetical delay comparison" tabindex="-1" aria-live="polite" hidden')
        self.assertIn('.stress-action button{width:100%;min-height:44px;',CSS)
        self.assertIn('.stress-output:focus-visible{outline:2px solid var(--blue);',CSS)
        self.assertNotRegex(HTML,r'<input[^>]*id="[^"]*stress')
    def test_no_implicit_optin_or_mixed_modes(self):
        self.assertEqual(APP.count('stress:true'),3)
        self.assertIn('stress?{...req.payload,stress:true}:req.payload',APP)
        self.assertIn('stress?{...payload,live:false,stress:true}',APP)
        self.assertIn('...(stress?{stress:true}:{})',APP)
        self.assertIn('if(stress&&(selectedMode()!=="auto_point_bus"||app.live||remember||forceLive))return',APP)
        self.assertIn('if(stress&&(!auto||live||app.live))return',APP)
        self.assertIn("if(stress&&(live||$('auto-profile-remember').checked||autoWatch.active||autoWatch.pending>0||watch.active||watch.pending>0))return",APP)
    def test_bounded_outcomes_and_scope_guard(self):
        self.assertIn("r.scenarios.length!==4",APP);self.assertIn("s.arrival_delay_minutes!==i*5",APP)
        self.assertIn("row.option!==k+1",APP);self.assertIn("stressGeneration!==pointStressGeneration",APP)
        self.assertIn("data?.live_requested!==false||data?.remember_requested===true",APP)
        self.assertIn("not a forecast, ETA or probability",APP)
        self.assertIn("No new route is selected.",APP)
if __name__=='__main__':unittest.main()
