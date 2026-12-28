"""Python-only V8 browser source contract; rendered interaction gate is separate."""
from pathlib import Path
import re
import unittest

ROOT=Path(__file__).resolve().parents[1]
WEB=ROOT/'transitsense'/'web'


class AgentUIContract(unittest.TestCase):
    def setUp(self):
        self.js=(WEB/'app.js').read_text(encoding='utf-8')
        self.html=(WEB/'index.html').read_text(encoding='utf-8')

    def test_visible_controls_are_explicit_and_off_by_default(self):
        ids=('profile','focus','depart','live','model','run','output')
        for field in ids:
            self.assertEqual(self.html.count(f'id="auto-agent-{field}"'),1)
        for flag in ('live','model'):
            element=re.search(fr'<input id="auto-agent-{flag}"[^>]*>',self.html)
            self.assertIsNotNone(element)
            self.assertNotIn('checked',element.group())
        self.assertIn('no names, IDs, dates, places or exact times',self.html)
        self.assertIn('Local answer works',self.js)

    def test_only_explicit_check_can_call_agent_and_stale_scope_is_ignored(self):
        self.assertEqual(self.js.count("api('auto-commute-agent',"),1)
        self.assertIn("$('auto-agent-run').addEventListener('click',checkCommuteAgent)",self.js)
        self.assertIn("if(!agentForeground(generation)||agentScopeKey()!==scope)return;",self.js)
        self.assertIn("if(resetOptions){$('auto-agent-live').checked=false;$('auto-agent-model').checked=false;}",self.js)
        self.assertIn("use_model:app.state?.model_configured===true&&$('auto-agent-model').checked",self.js)

    def test_history_focus_local_fallback_and_legacy_preserved(self):
        self.assertIn("if(history)$('auto-agent-live').checked=false;",self.js)
        self.assertIn("live:!history&&$('auto-agent-live').checked",self.js)
        self.assertIn("quota_fallback:'Gemini quota reached · Local answer'",self.js)
        self.assertIn("['P1','D1','H1'].includes(x)",self.js)
        self.assertIn('Exact-stop Gemini tools',self.html)
        self.assertIn('id="scenario"',self.html)
        self.assertIn('id="ask-button"',self.html)


if __name__=='__main__':unittest.main()
