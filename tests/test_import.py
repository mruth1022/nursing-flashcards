import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import import_doc  # noqa: E402

SAMPLE_PATH = ROOT / "tools" / "sample" / "sample_export.html"
SAMPLE = SAMPLE_PATH.read_text(encoding="utf-8")


class ImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.img_dir = Path(cls.tmp.name) / "img"
        cls.deck, cls.warnings = import_doc.extract(SAMPLE, img_dir=cls.img_dir)
        cls.by_prompt = {c["prompt"]: c for s in cls.deck["sections"] for c in s["cards"]}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_title_and_sections(self):
        self.assertEqual(self.deck["title"], "Sample Nursing Deck")
        names = [s["name"] for s in self.deck["sections"]]
        self.assertEqual(names, ["Vital Signs (Adult)", "Electrolytes & Labs", "Arterial Blood Gases"])

    def test_header_row_skipped_and_counts(self):
        counts = [len(s["cards"]) for s in self.deck["sections"]]
        self.assertEqual(counts, [5, 6, 2])
        self.assertNotIn("Term", self.by_prompt)
        self.assertEqual(self.deck["cardCount"], 13)

    def test_bold_from_css_class(self):
        hr = self.by_prompt["Normal adult heart rate"]["answerHtml"]
        self.assertIn("<p><b>60–100 bpm</b></p>", hr)

    def test_lists_merged_by_level_and_nested_levels(self):
        hr = self.by_prompt["Normal adult heart rate"]["answerHtml"]
        self.assertIn('<ul class="l0"><li>Bradycardia: &lt; 60 bpm</li><li>Tachycardia: &gt; 100 bpm</li></ul>', hr)
        self.assertIn('<ul class="l1"><li>Check apical pulse for a full minute before giving <i>digoxin</i></li></ul>', hr)

    def test_ordered_list_merged_and_bold_labels(self):
        bp = self.by_prompt["Blood pressure categories (ACC/AHA 2017)"]["answerHtml"]
        self.assertEqual(bp.count("<ol"), 1)
        self.assertIn("<li><b>Normal:</b> &lt; 120 / &lt; 80 mmHg</li>", bp)
        self.assertIn("<li><b>Stage 2:</b> ≥ 140 / ≥ 90</li>", bp)

    def test_links_unwrapped(self):
        bp = self.by_prompt["Blood pressure categories (ACC/AHA 2017)"]["answerHtml"]
        self.assertIn('<a href="https://www.ahajournals.org/doi/10.1161/HYP.0000000000000065" target="_blank" rel="noopener">AHA guideline</a>', bp)
        self.assertNotIn("google.com/url", bp)

    def test_br_and_empty_paragraphs(self):
        rr = self.by_prompt["Normal adult respiratory rate"]["answerHtml"]
        self.assertIn("if regular;<br>a full minute", rr)
        self.assertNotIn("<p></p>", rr)

    def test_unreadable_image_dropped_with_warning(self):
        # the sample references a relative file that does not exist -> dropped, warned
        t = self.by_prompt["Normal oral temperature"]["answerHtml"]
        self.assertNotIn("<img", t)
        self.assertTrue(any("image" in w for w in self.warnings))

    def test_underline_and_unicode(self):
        spo2 = self.by_prompt["Normal SpO₂"]["answerHtml"]
        self.assertIn("<u>88–92%</u>", spo2)

    def test_empty_prompt_row_merges_into_previous(self):
        aptt = self.by_prompt["aPTT"]["answerHtml"]
        self.assertIn("warfarin is monitored with PT/INR", aptt)

    def test_third_column_label(self):
        self.assertEqual(self.by_prompt["Normal ABG values"].get("label"), "high-yield")
        self.assertNotIn("label", self.by_prompt["ROME mnemonic"])

    def test_ids_stable_and_deck_scoped(self):
        self.assertEqual(import_doc.card_id("  Sodium (Na⁺) "), import_doc.card_id("sodium (na⁺)"))
        self.assertEqual(len(self.by_prompt["INR"]["id"]), 10)
        other, _ = import_doc.extract(SAMPLE, deck_key="other-doc")
        other_ids = {c["prompt"]: c["id"] for s in other["sections"] for c in s["cards"]}
        self.assertNotEqual(other_ids["INR"], self.by_prompt["INR"]["id"])

    def test_header_modes(self):
        keep, _ = import_doc.extract(SAMPLE, header_mode="keep")
        self.assertEqual(keep["cardCount"], 14)
        skip, _ = import_doc.extract(SAMPLE, header_mode="skip")
        self.assertEqual(skip["cardCount"], 11)

    def test_section_names_override_per_table(self):
        deck, _ = import_doc.extract(SAMPLE, section_names=["Vitals", "", "ABG"])
        self.assertEqual([s["name"] for s in deck["sections"]], ["Vitals", "Electrolytes & Labs", "ABG"])

    def test_no_style_block_plain_html(self):
        html = "<html><body><h2>Sec</h2><table><tr><td><b>Q1</b></td><td>A1<br>line2</td></tr><tr><td>Q2</td><td><ul><li>x</li></ul></td></tr></table></body></html>"
        deck, w = import_doc.extract(html)
        self.assertEqual(deck["cardCount"], 2)
        self.assertEqual(deck["sections"][0]["name"], "Sec")
        self.assertEqual(deck["sections"][0]["cards"][0]["answerHtml"], "A1<br>line2")
        self.assertEqual(deck["sections"][0]["cards"][1]["answerHtml"], '<ul class="l0"><li>x</li></ul>')

    def test_json_roundtrip(self):
        json.loads(json.dumps(self.deck))


PNG_1x1 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
JPG_STUB = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA="

REAL_STYLE_DOC = f"""
<html><head><style type="text/css">
.c2{{background-color:#ffff00}} .c49{{background-color:#ff0000;color:#ffffff}} .c5{{color:#ff0000}} .c3{{font-weight:700}}
.c9{{text-decoration:line-through}} .c12{{vertical-align:super;font-size:8pt}}
</style></head><body>
<table><tbody>
<tr><td><p><span>PT</span></p></td><td><p><span class="c2">11 - 12.5</span><span> seconds</span></p></td></tr>
<tr><td><p><span></span></p></td><td><p><span></span></p></td></tr>
<tr><td><h2><span>Pulmonary Embolism</span></h2></td><td><p><span class="c5">Sudden dyspnea</span></p></td></tr>
<tr><td><p><span>Treatment</span></p></td><td><p><span class="c49">Heparin</span><span class="c9"> old</span><span>x</span><span class="c12">2</span><img src="data:image/png;base64,{PNG_1x1}"></p></td></tr>
<tr><td><h2><span>Tuberculosis</span></h2></td><td><p><span>Granuloma</span></p></td></tr>
<tr><td><p><span> </span><img src="data:image/jpeg;base64,{JPG_STUB}"></p></td><td><p><span class="c3">Sinus Bradycardia</span></p><ul class="lst-kix_a-0"><li><span>Rate &lt; 60</span></li></ul></td></tr>
</tbody></table>
<table><tbody>
<tr><td><p><span>Na</span></p></td><td><p><span>135 - 145</span></p></td></tr>
</tbody></table>
</body></html>
"""


class RealStyleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.img_dir = Path(self.tmp.name) / "img"
        self.deck, self.warnings = import_doc.extract(REAL_STYLE_DOC, img_dir=self.img_dir, section_names=["Coag"])
        self.secs = {s["name"]: s for s in self.deck["sections"]}

    def tearDown(self):
        self.tmp.cleanup()

    def test_heading_rows_start_sections_until_table_end(self):
        self.assertEqual([s["name"] for s in self.deck["sections"]], ["Coag", "Pulmonary Embolism", "Tuberculosis", "Part 2"])
        self.assertEqual([c["prompt"] for c in self.secs["Coag"]["cards"]], ["PT"])
        self.assertEqual([c["prompt"] for c in self.secs["Pulmonary Embolism"]["cards"]], ["Pulmonary Embolism", "Treatment"])
        self.assertEqual([c["prompt"] for c in self.secs["Part 2"]["cards"]], ["Na"])

    def test_blank_row_skipped_silently(self):
        self.assertEqual(self.deck["cardCount"], 6)
        self.assertFalse(any("empty prompt" in w for w in self.warnings))

    def test_highlight_colour_strike_and_sup(self):
        pt = self.secs["Coag"]["cards"][0]["answerHtml"]
        self.assertEqual(pt, '<p><mark style="background-color:#ffff00">11 - 12.5</mark> seconds</p>')
        pe = self.secs["Pulmonary Embolism"]["cards"]
        self.assertEqual(pe[0]["answerHtml"], '<p><span style="color:#ff0000">Sudden dyspnea</span></p>')
        tx = pe[1]["answerHtml"]
        self.assertIn('<mark style="background-color:#ff0000;color:#ffffff">Heparin</mark>', tx)
        self.assertIn("<s> old</s>", tx)
        self.assertIn("x<sup>2</sup>", tx)

    def test_images_written_and_referenced(self):
        tx = self.secs["Pulmonary Embolism"]["cards"][1]
        self.assertIn('<img src="img/', tx["answerHtml"])
        self.assertEqual(tx["images"], 1)
        files = sorted(p.name for p in self.img_dir.iterdir())
        self.assertEqual(len(files), 2)
        self.assertTrue(any(f.endswith(".png") for f in files))
        self.assertTrue(any(f.endswith(".jpg") for f in files))

    def test_image_only_prompt_becomes_card(self):
        tb = self.secs["Tuberculosis"]["cards"]
        self.assertEqual([c["prompt"] for c in tb], ["Tuberculosis", "[Image] Sinus Bradycardia"])
        img = tb[1]
        self.assertTrue(img["imagePrompt"])
        self.assertTrue(img["id"].startswith("i"))
        self.assertIn("<img", img["promptHtml"])
        self.assertIn("Rate &lt; 60", img["answerHtml"])


UNIT_DOC = """
<html><body>
<table><tbody>
<tr><td><h1>Dosage Calculation</h1></td><td></td></tr>
<tr><td>Round to?</td><td>Tenths</td></tr>
</tbody></table>
<table><tbody>
<tr><td><h1>Unit 1</h1></td><td></td></tr>
<tr><td><h2>Heart Failure</h2></td><td></td></tr>
<tr><td>Cardiac Output</td><td>4-8 L/min</td></tr>
<tr><td><h2>EKG</h2></td><td></td></tr>
<tr><td>P wave</td><td>Atrial depolarization</td></tr>
</tbody></table>
<table><tbody>
<tr><td><h1>Unit 2</h1></td><td></td></tr>
<tr><td>PT</td><td>11-12.5 s</td></tr>
<tr><td><h2>Pulmonary Embolism</h2></td><td>Sudden dyspnea</td></tr>
<tr><td>Treatment</td><td>Heparin</td></tr>
<tr><td><h2>EKG</h2></td><td></td></tr>
<tr><td>QRS</td><td>Ventricular depolarization</td></tr>
</tbody></table>
</body></html>
"""


class UnitGroupingTests(unittest.TestCase):
    def setUp(self):
        self.deck, self.warnings = import_doc.extract(UNIT_DOC)
        self.secs = [(s.get("group"), s["name"], [c["prompt"] for c in s["cards"]]) for s in self.deck["sections"]]

    def test_two_levels_make_groups_and_sections(self):
        self.assertEqual(self.secs, [
            ("Dosage Calculation", "Dosage Calculation", ["Round to?"]),
            ("Unit 1", "Heart Failure", ["Cardiac Output"]),
            ("Unit 1", "EKG", ["P wave"]),
            ("Unit 2", "Unit 2", ["PT"]),
            ("Unit 2", "Pulmonary Embolism", ["Pulmonary Embolism", "Treatment"]),
            ("Unit 2", "EKG", ["QRS"]),
        ])

    def test_label_only_heading_rows_are_not_cards_and_not_warned(self):
        self.assertEqual(self.deck["cardCount"], 7)
        self.assertFalse(any("empty answer" in w for w in self.warnings))

    def test_heading_row_with_answer_is_still_a_card(self):
        pe = next(s for s in self.deck["sections"] if s["name"] == "Pulmonary Embolism")
        self.assertEqual(pe["cards"][0]["answerHtml"], "Sudden dyspnea")

    def test_single_level_has_no_groups(self):
        deck, _ = import_doc.extract(REAL_STYLE_DOC, section_names=["Coag"])
        self.assertTrue(all("group" not in s for s in deck["sections"]))


HEADING_ABOVE_DOC = """
<html><body>
<h1>Conception</h1>
<table><tbody>
<tr><td><h2>Preembryonic</h2></td><td></td></tr>
<tr><td>Gametogenesis</td><td>Meiosis</td></tr>
</tbody></table>
<h1>Intrapartum</h1>
<table><tbody>
<tr><td>5 Ps</td><td>Powers</td></tr>
<tr><td><h2>Labor</h2></td><td></td></tr>
<tr><td>Effacement</td><td>Thinning</td></tr>
</tbody></table>
<h1>Medications</h1>
<table><tbody>
<tr><td>BP meds</td><td>Labetalol</td></tr>
</tbody></table>
</body></html>
"""


class HeadingAboveTableTests(unittest.TestCase):
    def test_heading_above_table_with_subheadings_is_the_unit(self):
        deck, _ = import_doc.extract(HEADING_ABOVE_DOC)
        got = [(s.get("group"), s["name"], [c["prompt"] for c in s["cards"]]) for s in deck["sections"]]
        self.assertEqual(got, [
            ("Conception", "Preembryonic", ["Gametogenesis"]),
            ("Intrapartum", "Intrapartum", ["5 Ps"]),
            ("Intrapartum", "Labor", ["Effacement"]),
            (None, "Medications", ["BP meds"]),
        ])


HEADER_WORD_HEADING_DOC = """
<html><body>
<table><tbody>
<tr><td><h1>Ethics</h1></td><td></td></tr>
<tr><td><h2>Ethics</h2></td><td></td></tr>
<tr><td>Autonomy</td><td>Self-determination</td></tr>
</tbody></table>
<table><tbody>
<tr><td><h1>Definitions</h1></td><td></td></tr>
<tr><td><h2>Definitions</h2></td><td></td></tr>
<tr><td>Capacity</td><td>Ability to decide</td></tr>
</tbody></table>
<table><tbody>
<tr><td>Term</td><td>Definition</td></tr>
<tr><td>Tort</td><td>Civil wrong</td></tr>
</tbody></table>
</body></html>
"""


class HeaderWordHeadingTests(unittest.TestCase):
    def test_heading_row_with_header_word_is_kept_but_plain_header_row_is_skipped(self):
        # The app's HTML export puts each unit's H1 in the table's first row; "Definitions" must not be
        # mistaken for a column header, or the unit is lost on re-import. A plain "Term | Definition" row still is.
        deck, _ = import_doc.extract(HEADER_WORD_HEADING_DOC)
        got = [(s.get("group"), s["name"], [c["prompt"] for c in s["cards"]]) for s in deck["sections"]]
        self.assertEqual(got, [
            ("Ethics", "Ethics", ["Autonomy"]),
            ("Definitions", "Definitions", ["Capacity"]),
            (None, "Part 3", ["Tort"]),
        ])


def read_tests(decks_dir):
    """[(index entry, deck file)] in index order."""
    idx = json.loads((Path(decks_dir) / "index.json").read_text())
    return [(e, json.loads((Path(decks_dir) / e["file"]).read_text())) for e in idx["decks"]]


class MainMergeTests(unittest.TestCase):
    def test_reimport_replaces_same_doc_and_keeps_others(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "decks"
            a = Path(td) / "a.html"; a.write_text(SAMPLE, encoding="utf-8")
            b = Path(td) / "b.html"; b.write_text(REAL_STYLE_DOC, encoding="utf-8")
            self.assertEqual(import_doc.main([str(a), "--decks-dir", str(out), "--title", "Test A"]), 0)
            self.assertEqual(import_doc.main([str(b), "--decks-dir", str(out), "--title", "Test B"]), 0)
            tests = read_tests(out)
            self.assertEqual([e["title"] for e, _ in tests], ["Test A", "Test B"])
            self.assertEqual([e["file"] for e, _ in tests], ["a-html.json", "b-html.json"])
            self.assertEqual([d["cardCount"] for _, d in tests], [13, 6])
            self.assertEqual(json.loads((out / "index.json").read_text())["cardCount"], 19)
            # re-import A: replaced in place (order kept), rev goes up, B untouched
            b_before = (out / "b-html.json").read_text()
            self.assertEqual(import_doc.main([str(a), "--decks-dir", str(out), "--title", "Test A2"]), 0)
            tests = read_tests(out)
            self.assertEqual([e["title"] for e, _ in tests], ["Test A2", "Test B"])
            self.assertEqual([(e["rev"], d["rev"]) for e, d in tests], [(2, 2), (1, 1)])
            self.assertEqual((out / "b-html.json").read_text(), b_before)
            # --fresh drops the others and their files
            self.assertEqual(import_doc.main([str(a), "--decks-dir", str(out), "--fresh"]), 0)
            self.assertEqual([e["key"] for e, _ in read_tests(out)], ["a.html"])
            self.assertFalse((out / "b-html.json").exists())
            self.assertEqual(read_tests(out)[0][1]["rev"], 3)
            self.assertTrue((Path(td) / "img").exists())

    def test_title_suffix_stripped(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "decks"
            a = Path(td) / "a.html"; a.write_text(SAMPLE, encoding="utf-8")
            import_doc.main([str(a), "--decks-dir", str(out), "--title", "NS30A Final - Flashcards"])
            self.assertEqual(read_tests(out)[0][1]["title"], "NS30A Final")

    def test_edited_in_app_is_not_overwritten_without_force(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "decks"
            a = Path(td) / "a.html"; a.write_text(SAMPLE, encoding="utf-8")
            b = Path(td) / "b.html"; b.write_text(REAL_STYLE_DOC, encoding="utf-8")
            import_doc.main([str(a), "--decks-dir", str(out)])
            import_doc.main([str(b), "--decks-dir", str(out)])
            f = out / "a-html.json"
            d = json.loads(f.read_text()); d["editedInApp"] = True; d["title"] = "Her edit"; f.write_text(json.dumps(d))
            edited = f.read_text()
            self.assertEqual(import_doc.main([str(a), "--decks-dir", str(out)]), 3)
            self.assertEqual(f.read_text(), edited)
            self.assertEqual(import_doc.main([str(b), "--decks-dir", str(out), "--fresh"]), 3)  # would delete A
            self.assertTrue(f.exists())
            self.assertEqual(import_doc.main([str(a), "--decks-dir", str(out), "--force"]), 0)
            d = json.loads(f.read_text())
            self.assertNotIn("editedInApp", d)
            self.assertEqual(d["title"], "Sample Nursing Deck")

    def test_deck_file_names_are_safe(self):
        self.assertEqual(import_doc.deck_file_name("1fLx80jhl9mvRp0Cw27WZGiIOR_4aSw60ouHL-wjEQRA"), "1fLx80jhl9mvRp0Cw27WZGiIOR_4aSw60ouHL-wjEQRA.json")
        self.assertEqual(import_doc.deck_file_name("psych-units-5-12.html"), "psych-units-5-12-html.json")
        self.assertEqual(import_doc.deck_file_name("../x y"), "x-y.json")


class LabelDuplicateTests(unittest.TestCase):
    def _deck(self):
        card = lambda cid, prompt, ans: {"id": cid, "prompt": prompt, "promptHtml": f"<p>{prompt}</p>", "answerHtml": ans}
        return {"sections": [
            {"name": "Schizophrenia", "cards": [
                card("a", "Interactions!", "<p>Antipsychotics + <b>Nicotine</b></p>"),
                card("b", "Interactions!", "<p>Psychiatric Meds + Grapefruit</p>"),
                card("c", "Interactions!", "<p>No pairing here</p>"),
                card("d", "Unique", "<p>x</p>"),
            ]},
            {"name": "Mood Disorders", "cards": [card("e", "Panic Disorder", "<p>peak 10 min</p>")]},
            {"name": "Anxiety & Panic", "cards": [card("f", "panic  disorder", "<p>1 month</p>")]},
        ]}

    def test_section_or_pairing_added_and_ids_kept(self):
        deck = self._deck()
        self.assertEqual(import_doc.label_duplicate_prompts(deck), 5)
        cards = {c["id"]: c for s in deck["sections"] for c in s["cards"]}
        self.assertEqual(cards["a"]["prompt"], "Interactions! (Antipsychotics + ?)")
        self.assertEqual(cards["b"]["prompt"], "Interactions! (Psychiatric Meds + ?)")
        self.assertEqual(cards["c"]["prompt"], "Interactions! (3 of 3)")
        self.assertEqual(cards["d"]["prompt"], "Unique")
        self.assertEqual(cards["e"]["prompt"], "Panic Disorder (Mood Disorders)")
        self.assertEqual(cards["f"]["promptHtml"], "<p>panic  disorder (Anxiety &amp; Panic)</p>")

    def test_flag_is_remembered_on_reimport_and_can_be_turned_off(self):
        doc = UNIT_DOC.replace("P wave", "Round to?")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "decks"
            a = Path(td) / "a.html"; a.write_text(doc, encoding="utf-8")
            prompts = lambda: [c["prompt"] for s in read_tests(out)[0][1]["sections"] for c in s["cards"]]
            import_doc.main([str(a), "--decks-dir", str(out)])
            self.assertNotIn("Round to? (Dosage Calculation)", prompts())
            import_doc.main([str(a), "--decks-dir", str(out), "--label-duplicates"])
            self.assertIn("Round to? (Dosage Calculation)", prompts())
            import_doc.main([str(a), "--decks-dir", str(out)])
            self.assertIn("Round to? (Dosage Calculation)", prompts())
            import_doc.main([str(a), "--decks-dir", str(out), "--no-label-duplicates"])
            self.assertNotIn("Round to? (Dosage Calculation)", prompts())


if __name__ == "__main__":
    unittest.main()


class BehindRemoteTests(unittest.TestCase):
    """The importer refuses to run on a checkout that is behind GitHub (where app edits land)."""

    def git(self, cwd, *args):
        import subprocess
        subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                       env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(cwd)})

    def test_behind_remote_is_refused_until_pulled(self):
        import shutil
        if not shutil.which("git"):
            self.skipTest("git not installed")
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            self.git(td, "init", "-q", "--bare", "-b", "main", "remote.git")
            self.git(td, "clone", "-q", "remote.git", "me")
            self.git(td, "clone", "-q", "remote.git", "app")
            me, app = td / "me", td / "app"
            (me / "docs").mkdir()
            (me / "docs" / "x.txt").write_text("1")
            self.git(me, "add", "-A"); self.git(me, "commit", "-qm", "one"); self.git(me, "push", "-q", "origin", "HEAD:main")
            self.git(me, "branch", "-q", "--set-upstream-to=origin/main")
            self.git(app, "pull", "-q", "origin", "main")
            (app / "docs" / "x.txt").write_text("2")
            self.git(app, "commit", "-qam", "edit in the app"); self.git(app, "push", "-q", "origin", "HEAD:main")
            a = td / "a.html"; a.write_text(SAMPLE, encoding="utf-8")
            out = me / "docs" / "decks"
            self.assertEqual(import_doc.commits_behind(me / "docs"), 1)
            self.assertEqual(import_doc.main([str(a), "--decks-dir", str(out)]), 4)
            self.assertFalse(out.exists())
            self.git(me, "pull", "-q", "origin", "main")
            self.assertEqual(import_doc.main([str(a), "--decks-dir", str(out)]), 0)
            self.assertIsNone(import_doc.commits_behind(td))  # not a checkout
