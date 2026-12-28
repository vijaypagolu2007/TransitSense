"""Static contract for explicit foreground auto-watch UI; browser gate separate."""
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]/'transitsense'/'web'
APP=(ROOT/'app.js').read_text(encoding='utf-8')
HTML=(ROOT/'index.html').read_text(encoding='utf-8')

class AutoWatchUIContract(unittest.TestCase):
    def test_explicit_scoped_watch_start_only(self):
        self.assertEqual(APP.count("api('auto-watch-start'"),1)
        self.assertIn("api('auto-watch-start',{...scope,live:true})",APP)
        self.assertIn("$('auto-watch-start').addEventListener('click',startAutoWatch)",APP)
        self.assertIn('id="auto-watch-start" type="button" class="primary" disabled',HTML)
        self.assertIn('id="auto-watch-status" class="small muted" role="status"',HTML)
        self.assertEqual(APP.count("api('auto-watch-refresh'"),1)
        self.assertIn("api('auto-watch-refresh',{session_id:id})",APP)
    def test_foreground_only_and_bounded(self):
        self.assertIn('app.page===\'saved\'&&!document.hidden&&$(\'auto-profile-panel\').open&&$(\'auto-watch-panel\').open',APP)
        self.assertIn('Math.max(initial?0:60,wait)',APP)
        self.assertIn('rawRemaining>1800',APP)
        self.assertIn('data.session_id!==id',APP)
        self.assertIn('c.valid_for_seconds-elapsed',APP)
        self.assertIn("stopAutoWatch('Watch stopped because the selected check or profile changed.')",APP)
        self.assertIn("stopAutoWatch('Watch stopped when closed.')",APP)
        self.assertIn("api('auto-watch-stop',{session_id:id},{keepalive:true})",APP)

if __name__=='__main__': unittest.main()
