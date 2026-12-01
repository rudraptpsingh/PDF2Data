"""Contract: this repo pins the one shared taxonomy release, named by its entry in pins.json on powerlex-taxonomy main.

The shared file comes from $POWERLEX_TAXONOMY_PINS (a path), else powerlex-taxonomy main via `gh api`,
else the vendored copy (offline: then only the vendored files are checked against each other).
Re-pin with: python3 tools/vendor.py --into <this repo> --lang py   (run in powerlex-taxonomy at the pinned tag)
"""
import hashlib
import json
import os
import subprocess
import unittest
from pathlib import Path

VENDOR = Path(__file__).resolve().parents[1] / "vendor/powerlex-taxonomy"

REPO = "PDF2Data"  # its entry in pins.json


def shared_pins():
    if os.environ.get("POWERLEX_TAXONOMY_PINS"):
        p = os.environ["POWERLEX_TAXONOMY_PINS"]
        return p, json.loads(Path(p).read_text())
    try:
        raw = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                              "repos/rudraptpsingh/powerlex-taxonomy/contents/pins.json"],
                             capture_output=True, text=True, timeout=20, check=True).stdout
        return "powerlex-taxonomy main", json.loads(raw)
    except (OSError, subprocess.SubprocessError, ValueError):
        return "vendored pins.json (offline)", json.loads((VENDOR / "pins.json").read_text())


class TaxonomyPin(unittest.TestCase):
    def test_pin_is_the_shared_release(self):
        pin = json.loads((VENDOR / "PIN.json").read_text())
        source, shared = shared_pins()
        shared = (shared.get("pins") or {}).get(REPO) or shared  # this repo's entry; a release moves only the repos it affects
        self.assertEqual((pin["version"], pin["sha256"]), (shared["version"], shared["sha256"]),
                         f"vendored taxonomy {pin['version']} differs from the shared pin {shared['version']} ({source}); re-vendor")

    def test_vendored_bundle_is_the_pinned_one(self):
        pin = json.loads((VENDOR / "PIN.json").read_text())
        bundle = json.loads((VENDOR / "powerlex-taxonomy.json").read_text())
        body = {k: v for k, v in bundle.items() if k != "sha256"}
        self.assertEqual((bundle["version"], bundle["sha256"]), (pin["version"], pin["sha256"]))
        digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(digest, pin["sha256"])


if __name__ == "__main__":
    unittest.main()
