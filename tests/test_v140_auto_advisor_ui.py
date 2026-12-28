"""Static contract; rendered/HTTP interactions covered by browser gate."""
from pathlib import Path
import unittest

WEB=Path(__file__).resolve().parents[1]/"transitsense"/"web"

class AutoAdvisorUIContract(unittest.TestCase):
    def setUp(self):
        self.js=(WEB/"app.js").read_text(encoding="utf-8")
        self.html=(WEB/"index.html").read_text(encoding="utf-8")
        self.css=(WEB/"style.css").read_text(encoding="utf-8")

    def test_one_explicit_button_in_existing_saved_panel(self):
        panel=self.html.split('id="auto-profile-panel"',1)[1].split('</section>',1)[0]
        self.assertIn('id="auto-profile-advisor"',panel)
        self.assertEqual(self.html.count('id="auto-profile-advisor"'),1)
        self.assertEqual(self.js.count("api('auto-departure-advisor',"),1)
        self.assertIn("$('auto-profile-advisor').addEventListener('click'",self.js)
        self.assertIn('min-height:44px',self.css.split('.auto-profile-advisor>button',1)[1].split('}',1)[0])
        self.assertIn('aria-live="polite"',panel)

    def test_no_apply_or_automatic_recheck(self):
        renderer=self.js.split('function renderAutoDepartureComparison(',1)[1].split('async function showAutoHistory',1)[0]
        self.assertNotIn("check-auto-commute",renderer)
        self.assertNotIn("save-auto-commute",renderer)
        self.assertNotIn("add(row,'button'",renderer)
        self.assertNotIn("candidate_fingerprint",renderer)
        self.assertNotIn("scope_key",renderer)
        self.assertIn("Comparison only",renderer)
        self.assertIn("autoDepartureCurrent(scope,generation)",renderer)

    def test_absolute_scope_and_partial_warnings(self):
        self.assertIn("p.arrive_by<p.depart_time?86400000:0",self.js)
        self.assertIn("Latest sampled schedule fit",self.js)
        self.assertIn("0 min margin · no buffer",self.js)
        self.assertIn("Partial comparison",self.js)
        self.assertIn("No sampled schedule fit established",self.js)
        self.assertIn("data.latest_sampled_fit_index!==latest",self.js)

if __name__=="__main__":unittest.main()
