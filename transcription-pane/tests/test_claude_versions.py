"""Fixture provenance hash verification for stored Claude transcripts."""
import hashlib
import json
import unittest
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures/claude"


class VersionTests(unittest.TestCase):
    def test_fixture_provenance_hashes_and_separate_exact_versions(self):
        manifest = json.loads((FIXTURES / "provenance.json").read_text())
        for name, version in (("native-2.1.296.jsonl", "2.1.296"), ("headless-2.1.299.jsonl", "2.1.299")):
            with self.subTest(fixture=name):
                evidence = manifest[name]
                self.assertEqual(evidence["cliVersion"], version)
                self.assertEqual(hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest(), evidence["fixtureSha256"])
                self.assertEqual(len(evidence["sourceSha256"]), 64)
                self.assertIn("NOT original bytes", evidence["sanitization"])
        self.assertNotEqual(manifest["native-2.1.296.jsonl"]["sourceSha256"], manifest["headless-2.1.299.jsonl"]["sourceSha256"])


if __name__ == "__main__":
    unittest.main()
