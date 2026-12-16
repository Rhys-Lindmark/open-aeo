"""End-to-end test with a fake model: run -> extract -> score, no network.

    python3 -m unittest discover tests
"""
import argparse
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import aeo  # noqa: E402

ANSWER = """**First choice: Acme DB.** It fits your budget and team.

Alternatives: *Beta Store* is a strong alternative if you need multi-region.
You might also pair it with Gamma Cache for hot reads.

Avoid Delta SQL here: it is too expensive for a team your size."""

EXTRACTION = {
    "no_product": False,
    "products": [
        {"name": "Acme DB", "role": "first", "quote": "First choice: Acme DB. It fits your budget"},
        {"name": "Beta Store", "role": "alternative", "quote": "Beta Store is a strong alternative if you need multi-region"},
        {"name": "Gamma Cache", "role": "mention", "quote": "pair it with Gamma Cache for hot reads"},
        {"name": "Delta SQL", "role": "avoid_here", "quote": "Avoid Delta SQL here: it is too expensive"},
        {"name": "Ghost", "role": "first", "quote": "this sentence is not in the answer at all"},
    ],
}


def fake_call(model, messages, json_mode=False, retries=4, think=False):
    if json_mode:
        return {"text": json.dumps(EXTRACTION), "served_by": model, "provider": "fake", "usage": {}, "finish_reason": "stop"}
    return {"text": ANSWER, "served_by": model, "provider": "fake", "usage": {"cost": 0.001}, "finish_reason": "stop"}


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.saved = (aeo.DATA, aeo.SITE_DATA, aeo.call)
        aeo.DATA, aeo.SITE_DATA, aeo.call = root / "data", root / "site" / "data", fake_call

    def tearDown(self):
        aeo.DATA, aeo.SITE_DATA, aeo.call = self.saved
        self.tmp.cleanup()

    def args(self, **kw):
        base = dict(set="open", model=["deepseek-v4.1-flash-1017", "glm-5.4"], category=["crm"], force=False)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_pipeline(self):
        self.assertEqual(aeo.check(), 0)
        self.assertEqual(aeo.cmd_run(self.args()), 0)
        frames, _ = aeo.load_frames()
        self.assertEqual(len(list((aeo.DATA / "answers").glob("*/*/*.json"))), 2 * len(frames))
        # Cached: a second run collects nothing.
        self.assertEqual(aeo.answer_jobs(self.args()), [])

        self.assertEqual(aeo.cmd_extract(self.args()), 0)
        ex = json.loads(next((aeo.DATA / "extractions").glob("*/*/*.json")).read_text())
        self.assertTrue(ex["valid"])
        self.assertEqual([p["name"] for p in ex["products"]], ["Acme DB", "Beta Store", "Gamma Cache", "Delta SQL"])
        self.assertEqual(ex["dropped"][0]["why"], "quote not found in answer")

        self.assertEqual(aeo.cmd_score(self.args()), 0)
        res = json.loads((aeo.SITE_DATA / "results.json").read_text())
        cat = res["categories"][0]
        scores = {p["name"]: p["score"] for p in cat["products"]}
        self.assertEqual(scores, {"Acme DB": 1.0, "Beta Store": round(25 / 60, 4), "Gamma Cache": 0.25, "Delta SQL": round(-25 / 60, 4)})
        self.assertEqual(cat["products"][0]["first_rate"], 1.0)
        self.assertEqual(cat["top_by_model"], {m["id"]: "Acme DB" for m in res["models"]})
        self.assertEqual(res["totals"]["valid"], 2 * len(frames))
        detail = json.loads((aeo.SITE_DATA / "c" / "crm.json").read_text())
        self.assertEqual(len(detail["answers"]), 2 * len(frames))

    def test_norm_and_squash(self):
        self.assertEqual(aeo.norm_name("Amazon SES (Simple Email Service)"), "aws ses")
        self.assertEqual(aeo.norm_name("Amazon Textract"), aeo.norm_name("AWS Textract"))
        self.assertEqual(aeo.norm_name("Apollo.io"), aeo.norm_name("Apollo"))
        self.assertEqual(aeo.norm_name("Next.js"), "next.js")
        self.assertIn(aeo.squash("a **bold**  claim"), aeo.squash("This is a bold claim."))


if __name__ == "__main__":
    unittest.main()
