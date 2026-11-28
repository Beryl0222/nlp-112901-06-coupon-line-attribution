"""核对资料交换包与原文读取。"""

import json
from pathlib import Path
import subprocess
import sys
import unittest

from inspect_inputs import read_records

PACKAGE = Path(__file__).resolve().parents[1] / "materials" / "inbox.json"


class InputPackageTests(unittest.TestCase):
    def test_document_identifiers_and_references(self):
        records = read_records(PACKAGE)
        identifiers = {item["id"] for item in records}
        self.assertEqual(len(records), len(identifiers))
        self.assertEqual([item["received_order"] for item in records], list(range(1, len(records) + 1)))
        for item in records:
            with self.subTest(record=item["id"]):
                self.assertTrue(item["text"].strip())
                self.assertTrue(item["namespace"])
                self.assertNotIn(item["id"], item["references"])
                self.assertLessEqual(set(item["references"]), identifiers)

    def test_referenced_text_can_be_read_verbatim(self):
        records = {item["id"]: item for item in read_records(PACKAGE)}
        self.assertGreaterEqual(set(records), {'r08', 'r07'})
        self.assertIn('r07', records['r08']["references"])
        self.assertIn('只退景区门票80', records['r08']["text"])
        process = subprocess.run(
            [sys.executable, "inspect_inputs.py", str(PACKAGE), "--record", 'r08'],
            check=True, capture_output=True, text=True, encoding="utf-8",
            cwd=PACKAGE.parents[1],
        )
        self.assertEqual(json.loads(process.stdout), records['r08'])
