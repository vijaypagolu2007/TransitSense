"""Static local map app contracts.

The v0.5 baseline remains intact in its separate release. These guards target
v0.6's new map-first DOM; actual rendering/keyboard/pointer tests are separate.
"""
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest

WEB = Path(__file__).resolve().parents[1] / "transitsense" / "web"


class Document(HTMLParser):
    def __init__(self, raw):
        super().__init__()
        self.elements = []
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def named(self, name):
        matches = [(tag, attrs) for tag, attrs in self.elements if attrs.get("id") == name]
        if len(matches) != 1:
            raise AssertionError(f"Expected one element #{name}: {matches}")
        return matches[0]


class WebUIContractTests(unittest.TestCase):
    def setUp(self):
        self.html = (WEB / "index.html").read_text(encoding="utf-8")
        self.js = (WEB / "app.js").read_text(encoding="utf-8")
        self.css = (WEB / "style.css").read_text(encoding="utf-8")
        self.doc = Document(self.html)

    def test_unique_ids_and_script_dom_contract(self):
        ids = Counter(attrs["id"] for _, attrs in self.doc.elements if "id" in attrs)
        self.assertFalse([name for name, count in ids.items() if count != 1])
        for name in re.findall(r'\$\(\s*["\']([^"\']+)["\']\s*\)', self.js):
            with self.subTest(id=name):
                self.assertIn(name, ids)

    def test_required_map_first_workflows(self):
        controls = {
            "map": "div", "plan-form": "form", "commute-mode": "select",
            "origin-query": "input", "destination-query": "input",
            "search-origin": "button", "search-destination": "button",
            "pick-point": "button", "cancel-pick": "button", "advanced": "details",
            "chat-dialog": "dialog", "chat-open": "button", "chat-close": "button",
            "stop-board-pin": "button", "depart-at": "input",
            "arrive-by": "input", "max-transfers": "select",
            "check-button": "button", "street-online": "input", "retry-street-map":"button",
            "search-kind":"select",
            "live-opt-in": "button", "theme-select": "select",
            "settings-live":"button","settings-saved":"button","settings-agent":"button","settings-close":"button", "settings-dialog":"dialog",
            "live-info-toggle": "button", "show-unmatched": "input",
            "marker-prev": "button", "marker-next": "button", "refresh-evidence": "button",
            "zoom-in": "button", "zoom-out": "button", "map-reset": "button",
            "journey-sheet": "section", "expand-sheet": "button",
            "view-evidence": "button", "compare-mode": "button",
            "save-trip-shortcut": "button", "commute-select": "select",
            "commute-name": "input", "default-depart": "input", "save-form": "form",
            "save-button": "button", "open-commute": "button", "forget-button": "button",
            "remember-button": "button", "agent-commute": "select", "agent-depart-at": "input",
            "agent-live": "input", "ask-question": "input", "ask-button": "button",
            "scenario": "select", "replay-button": "button", "refresh-state": "button",
            "live-tab": "button", "saved-tab": "button", "agent-tab": "button",
        }
        for key, tag in controls.items():
            with self.subTest(id=key):
                self.assertEqual(self.doc.named(key)[0], tag)
        for key in ("check-button", "save-button"):
            self.assertEqual(self.doc.named(key)[1].get("type"), "submit")
        for key, tag in controls.items():
            if tag == "button" and key not in {"check-button", "save-button"}:
                self.assertEqual(self.doc.named(key)[1].get("type"), "button")
        for key in ("search-results", "live-info", "journey-summary", "sheet-detail",
                    "decision-output", "schedule-output", "live-output", "compare-output",
                    "memory-output", "ask-output", "replay-output", "commute-summary",
                    "global-status", "global-error", "index-help", "departure-note",
                    "marker-list", "marker-list-details", "marker-list-count", "decision-change"):
            self.doc.named(key)

    def test_no_manual_coordinate_entry_even_under_advanced(self):
        for removed in ("pin-lat", "pin-lon", "coords-origin", "coords-destination",
                        "coordinates-note", "coordinate-fields", "Enter map coordinates instead"):
            self.assertNotIn(removed, self.html + self.css + self.js)
        self.assertNotRegex(self.html, r"(?i)\b(latitude|longitude)\b")
        self.assertIn('id="pick-point"', self.html)
        self.assertIn('id="stop-board-pin"', self.html)

    def test_labels_accessible_controls_and_navigation_targets(self):
        ids = {attrs["id"] for _, attrs in self.doc.elements if "id" in attrs}
        for tag, attrs in self.doc.elements:
            if tag == "label" and "for" in attrs:
                self.assertIn(attrs["for"], ids)
            for name in ("aria-controls", "aria-labelledby", "aria-describedby"):
                for target in attrs.get(name, "").split():
                    self.assertIn(target, ids, f"{name} references missing #{target}")
        labels = {attrs.get("for") for tag, attrs in self.doc.elements if tag == "label"}
        for key in ("commute-select", "commute-name", "commute-mode", "origin-query",
                    "destination-query", "default-depart", "arrive-by", "max-transfers",
                    "depart-at", "ask-question", "scenario", "agent-commute",
                    "agent-depart-at", "theme-select", "street-online", "search-kind"):
            self.assertIn(key, labels)
        for key in ("zoom-in", "zoom-out", "map-reset", "expand-sheet", "toggle-search"):
            self.assertTrue(self.doc.named(key)[1].get("aria-label"), key)
        for tab, panel in (("live-tab", "live-panel"), ("saved-tab", "saved-panel"),
                           ("agent-tab", "agent-panel")):
            self.assertEqual(self.doc.named(tab)[1].get("aria-controls"), panel)
            self.assertEqual(self.doc.named(tab)[1].get("aria-pressed"),
                             "true" if tab == "live-tab" else "false")
            self.assertEqual("hidden" in self.doc.named(panel)[1], tab != "live-tab")
        self.assertIn("hidden", self.doc.named("sheet-detail")[1])
        self.assertEqual(self.doc.named("expand-sheet")[1].get("aria-expanded"), "false")
        self.assertEqual(self.doc.named("live-info-toggle")[1].get("aria-expanded"), "false")
        self.assertIn("hidden", self.doc.named("live-info-content")[1])
        self.assertEqual(self.doc.named("show-unmatched")[1].get("type"), "checkbox")

    def test_local_assets_and_safe_external_attribution(self):
        for tag, attrs in self.doc.elements:
            for name in attrs:
                self.assertFalse(name.startswith("on"), f"Inline handler {tag}.{name}")
            self.assertNotIn("style", attrs)
            self.assertNotIn(tag, {"iframe", "frame", "object", "embed", "base"})
            for name in ("src", "href", "xlink:href", "srcset", "action", "formaction"):
                if name not in attrs:
                    continue
                value = attrs[name]
                if tag == "a" and name == "href" and value.startswith("https://"):
                    self.assertRegex(value, r"^https://(?:api\.reclaim\.city|openfreemap\.org|www\.openstreetmap\.org|openmaptiles\.org)(?:/|$)")
                    self.assertIn("noopener", attrs.get("rel", ""))
                    continue
                self.assertFalse(value.startswith("//"))
                self.assertNotRegex(value, r"(?i)^\s*[a-z][a-z0-9+.-]*:")
                self.assertNotIn(name, {"srcset", "action", "formaction"})
        scripts = [attrs.get("src") for tag, attrs in self.doc.elements if tag == "script"]
        styles = [attrs.get("href") for tag, attrs in self.doc.elements
                  if tag == "link" and attrs.get("rel") == "stylesheet"]
        self.assertIn("/app.js", scripts)
        self.assertIn("/map.js", scripts)
        self.assertIn("/style.css", styles)
        self.assertIn("/map.css", styles)
        for path in scripts + styles:
            self.assertTrue(path and path.startswith("/"))
            self.assertTrue((WEB / path.lstrip("/")).is_file(), path)
        self.assertNotRegex(self.css, r"(?i)@import\b|url\(\s*['\"]?\s*(?:https?:|//)")
        self.assertNotRegex(self.html, r"<style\b")
        self.assertEqual(self.html.count("__TRANSITSENSE_TOKEN__"), 1)

    def test_no_implicit_opt_in_or_hidden_model_gate(self):
        for key in ("live-opt-in",):
            self.assertEqual(self.doc.named(key)[1].get("aria-pressed"), "false")
        for key in ("street-online", "agent-live", "auto-agent-live", "auto-agent-model"):
            self.assertNotIn("checked", self.doc.named(key)[1])
        self.assertEqual(self.doc.named("chat-open")[1]["aria-controls"], "chat-dialog")
        self.assertEqual(self.doc.named("map-reset")[1]["aria-label"], "Reset map")
        self.assertIn('getItem("transitsense-street-online")==="true"', self.js)
        self.assertNotIn("satellite", {attrs.get("value") for tag,attrs in self.doc.elements if tag=="option"})
        self.assertIn("X-TransitSense-Token", self.js)
        self.assertRegex(self.js, r"\bfetch\s*\(")
        self.assertNotRegex(self.js, r"\b(?:sendBeacon|WebSocket|EventSource)\s*\(")
        self.assertNotRegex(self.js, r"navigator\s*\.\s*geolocation")
        self.assertGreaterEqual(len(re.findall(r"\bconfirm\s*\(", self.js)), 2)

    def test_no_unsafe_dom_string_sinks_in_app(self):
        for pattern in (r"\.\s*(?:innerHTML|outerHTML)\s*=",
                        r"\.\s*(?:insertAdjacentHTML|write|writeln)\s*\(",
                        r"\beval\s*\(", r"\bnew\s+Function\s*\("):
            self.assertNotRegex(self.js, pattern)
        self.assertIn("textContent", self.js)

    def test_backend_actions_and_explicit_simulation_cases(self):
        actions = set(re.findall(r'\bapi\(\s*["\']([^"\']+)["\']', self.js))
        actions.update(re.findall(r'\bendpoint\s*:\s*["\']([^"\']+)["\']', self.js))
        self.assertTrue({"state", "search", "save", "forget", "check", "ask", "replay",
                         "plan", "recommend", "nearby", "map-snapshot", "places", "multimodal", "save-point-commute",
                         "check-point-commute", "point-history", "forget-point-commute",
                         "watch-start", "watch-refresh", "watch-stop", "stop-board"} <= actions, actions)
        values = {attrs.get("value") for tag, attrs in self.doc.elements if tag == "option"}
        self.assertTrue({"observed", "no_match", "stale", "cancellation",
                         "metro_advisory", "version_mismatch", "system", "light", "dark"} <= values)
        self.assertIn("SYNTHETIC", self.html.upper())
        self.assertIn("SIMULATED", self.html.upper())
        self.assertRegex(self.js, r"synthetic\s*!==\s*true")


if __name__ == "__main__":
    unittest.main()
