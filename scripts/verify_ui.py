"""Browser-independent frontend test: actual app JS + real localhost HTTP.

Node uses a deliberately limited DOM/event adapter and actual offline SVG map code. The
backend reads verified synthetic GTFS indexes; map snapshots and model tools
use controlled fixtures. It does not assert CSS/layout/browser accessibility.
Use scripts/verify_browser.py separately for a real-browser gate.
"""
from html.parser import HTMLParser
import json
from pathlib import Path
import subprocess
from urllib.request import urlopen

from ui_fixture import ROOT, HOSTILE, fixture_service, server_context, BUS_STATUS, POSITIONS

VOID = set("area base br col embed hr img input link meta param source track wbr".split())


class Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = {"tag": "document", "attrs": {}, "children": []}
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": dict(attrs), "children": []}
        self.stack[-1]["children"].append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i]["tag"] == tag:
                self.stack[i:] = []
                break

    def handle_data(self, data):
        self.stack[-1]["children"].append(data)


def read(url):
    with urlopen(url, timeout=10) as response:
        return response.read().decode("utf-8")


def run_node(service, mode, temp):
    with server_context(service) as origin:
        parser = Parser()
        parser.feed(read(origin + "/"))
        parser.close()
        file = temp / (mode + "-payload.json")
        file.write_text(json.dumps({"tree": parser.root, "js": read(origin + "/app.js"),
                                   "mapJS": read(origin + "/map.js"), "origin": origin,
                                   "mode": mode, "hostile": HOSTILE},
                                  ensure_ascii=False), encoding="utf-8")
        subprocess.run(["node", str(ROOT / "scripts/ui_harness.js"), str(file)],
                       check=True, timeout=120, cwd=ROOT)


def main():
    with fixture_service("clean") as (clean, info):
        run_node(clean, "clean", info["temp"])
        assert not clean.memory_db.exists()
        assert not clean.index_dir.exists()
        assert not info["source_calls"] and not info["live_calls"] and not info["model_calls"]
    with fixture_service("indexed") as (indexed, info):
        run_node(indexed, "indexed", info["temp"])
        assert len(info["model_calls"]) == 1, info["model_calls"]
        assert info["source_calls"], "Live snapshot fixture must have been exercised"
        assert set(info["source_calls"]) == {BUS_STATUS, POSITIONS}, info["source_calls"]
        # HTTP integration suite checks immediate shared-cache reuse precisely.
        # This longer UI script may legitimately cross a 30-second cache boundary.
    print("Verified actual app script + real loopback HTTP with synthetic fixtures; no real provider/model calls. Rendered layout tested separately.")


if __name__ == "__main__":
    main()
