"""The map may lose nothing from the plan. Each test states one way it could."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import plan_map as P

PLAN = """Intro words.

# Notes
Keep notes.

```
# not a heading, this is code
```

## Search
Find notes.

# Prices
Ten dollars.
"""


class MapCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.plan = Path(tmp.name)
        (self.plan / "plan.md").write_text(PLAN)
        self.top, self.notes, self.search, self.prices = list(P.sections(self.plan))
        self.map = {
            "jobs": [
                {"name": "app-notes", "needs": [], "sections": [self.top, self.notes], "gaps": []},
                {"name": "app-search", "needs": ["app-notes"], "sections": [self.search], "gaps": []},
            ],
            "owner": {},
            "not_software": {self.prices: "a price, not a program"},
        }

    def faults(self):
        return "\n".join(P.faults(self.map, P.sections(self.plan)))

    def state(self, *done):
        return P.state(self.map, set(done))

    def test_headings_inside_code_do_not_split_a_section(self):
        self.assertEqual([s["title"] for s in P.sections(self.plan).values()], ["(top)", "Notes", "Search", "Prices"])

    def test_every_word_of_the_plan_is_in_exactly_one_section(self):
        self.assertEqual("".join(s["text"] for s in P.sections(self.plan).values()), PLAN)

    def test_a_good_map_has_no_faults(self):
        self.assertEqual(self.faults(), "")

    def test_a_dropped_section_is_named(self):
        self.map["jobs"][1]["sections"] = [self.notes]
        self.assertIn(f"not on the map: {self.search} (Search)", self.faults())

    def test_a_picture_in_the_plan_cannot_be_ignored(self):
        (self.plan / "design.pdf").write_bytes(b"%PDF")
        self.assertIn("not on the map: design.pdf#", self.faults())

    def test_a_hidden_file_in_the_plan_cannot_be_ignored(self):
        (self.plan / ".parts").mkdir()
        (self.plan / ".parts/more.md").write_text("# More\nBuild this too.\n")
        (self.plan / ".DS_Store").write_bytes(b"x")  # the Mac's own litter is not the plan
        self.assertIn("not on the map: .parts/more.md#", self.faults())
        self.assertNotIn("DS_Store", self.faults())

    def test_the_owners_answer_written_as_the_setup_page_says_moves_the_plan_on(self):
        job = self.map["jobs"][0]
        job["gaps"] = [{"question": "Which color?", "owner": "design"}]
        self.map["owner"][self.prices] = self.map["not_software"].pop(self.prices)
        self.assertEqual(self.state()[0], "OWNER")
        answer = {"question": "Which color?", "answer": "Blue", "source": "the owner, 1 January"}
        job["gaps"] = [answer]
        del self.map["owner"][self.prices]
        self.map["jobs"].append({"name": "app-prices", "needs": [], "sections": [self.prices], "gaps": [answer]})
        self.assertEqual(self.faults(), "")
        self.assertEqual(self.state(), ("NEXT", "app-notes"))
        self.assertEqual(self.state("app-notes", "app-search"), ("NEXT", "app-prices"))

    def test_only_the_owners_own_matters_may_wait_for_the_owner(self):
        gap = {"question": "What is the package called?"}
        for kind in P.OWNER_KINDS:
            self.assertIsNone(P.gap_fault({**gap, "owner": kind}))
        for kind in (True, False, None, "", "technical", "Money", ["money"], {"money": 1}):
            self.assertIn("open gap again", P.gap_fault({**gap, "owner": kind}) or "", kind)
        self.assertIsNotNone(P.gap_fault({**gap, "owner": "money", "answer": "x", "source": "y"}))

    def test_a_changed_plan_makes_the_map_stale(self):
        (self.plan / "plan.md").write_text(PLAN.replace("Find notes", "Find notes fast"))
        faults = self.faults()
        self.assertIn(f"no longer in the plan: {self.search}", faults)
        self.assertIn("not on the map: plan.md#", faults)

    def test_two_equal_sections_stay_two(self):
        (self.plan / "plan.md").write_text("# A\nx\n# A\nx\n")
        self.assertEqual(len(P.sections(self.plan)), 2)

    def test_left_out_needs_a_reason_and_cannot_also_be_built(self):
        self.map["not_software"][self.prices] = " "
        self.map["owner"][self.search] = "which search?"
        self.assertIn("needs a reason", self.faults())
        self.assertIn("more than one place", self.faults())

    def test_bad_order_is_refused(self):
        self.map["jobs"][0]["needs"] = ["app-search"]
        self.assertIn("wait for each other", self.faults())
        self.map["jobs"][0]["needs"] = ["app-ghost"]
        self.assertIn("app-ghost", self.faults())

    def test_bad_names_twice_and_empty_jobs_are_refused(self):
        self.map["jobs"] += [{"name": "App1", "needs": [], "sections": [], "gaps": []}, dict(self.map["jobs"][0])]
        faults = self.faults()
        self.assertIn("job name", faults)
        self.assertIn("no section", faults)
        self.assertIn("twice", faults)

    def test_wrong_shape_is_a_fault_and_not_a_crash(self):
        for bad in ([], {}, {"jobs": 1, "owner": {}, "not_software": {}},
                    {"jobs": ["x"], "owner": {}, "not_software": {}},
                    {"jobs": [{"name": "app-notes", "needs": "app", "sections": [1], "gaps": [1]}],
                     "owner": [], "not_software": {}}):
            self.assertTrue(P.faults(bad, P.sections(self.plan)), bad)

    def test_an_empty_plan_is_a_fault(self):
        (self.plan / "plan.md").unlink()
        self.assertIn("plan is empty", self.faults())

    def test_an_answered_gap_needs_its_source(self):
        self.map["jobs"][1]["gaps"] = [{"question": "Which words match?", "answer": "the start", "source": ""}]
        self.assertIn("source", self.faults())

    # what counts as built
    def test_a_written_job_cannot_be_given_more_of_the_plan(self):
        planned = {"app-notes": [self.top]}
        said = "\n".join(P.faults(self.map, P.sections(self.plan), planned))
        self.assertIn("app-notes was already written for", said)
        self.map["jobs"][0]["sections"] = [self.top]
        self.map["jobs"][1]["sections"] = [self.search, self.notes]
        self.assertEqual(P.faults(self.map, P.sections(self.plan), planned), [])

    def test_a_written_job_cannot_leave_the_map(self):
        said = "\n".join(P.faults(self.map, P.sections(self.plan), {"app-old": [self.search]}))
        self.assertIn("app-old must stay on the map", said)

    def test_a_written_job_whose_sections_are_gone_may_leave(self):
        self.assertEqual(P.faults(self.map, P.sections(self.plan), {"app-old": ["plan.md#0000000000"]}), [])

    def test_a_job_older_than_the_map_earns_no_credit(self):
        said = "\n".join(P.faults(self.map, P.sections(self.plan), {}, {"app-search"}))
        self.assertIn("app-search is older than this map", said)

    def test_a_map_without_jobs_and_a_repair_name_are_refused(self):
        self.map["jobs"][1]["name"] = "app-notes-fix"
        self.assertIn("repair of another job", self.faults())
        everything = {ident: "no" for ident in P.sections(self.plan)}
        self.assertIn("no job at all", "\n".join(P.faults(
            {"jobs": [], "owner": {}, "not_software": everything}, P.sections(self.plan))))

    def test_the_command_checks_what_counts_as_built(self):
        files = self.plan.parent / f"{self.plan.name}-files"
        files.mkdir()
        self.addCleanup(shutil.rmtree, files)
        (files / "map.json").write_text(json.dumps(self.map))
        (files / "planned.json").write_text(json.dumps({"app-notes": [self.top]}))
        command = [sys.executable, "-B", P.__file__, "check", "--plan", str(self.plan), "--map", str(files / "map.json")]
        self.assertEqual(subprocess.run(command, capture_output=True).returncode, 0)
        run = subprocess.run([*command, "--planned", str(files / "planned.json")], capture_output=True, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("already written for", run.stdout)

    # what comes next
    def test_jobs_come_in_order_and_built_only_at_the_end(self):
        self.assertEqual(self.state(), ("NEXT", "app-notes"))
        self.assertEqual(self.state("app-notes"), ("NEXT", "app-search"))
        self.assertEqual(self.state("app-notes", "app-search")[0], "BUILT")

    def test_an_open_gap_goes_to_research_before_its_job(self):
        self.map["jobs"][0]["gaps"] = [{"question": "Where are notes kept?"}]
        self.assertEqual(self.faults(), "")
        self.assertEqual(self.state(), ("RESEARCH", "app-notes"))

    def test_an_owner_gap_holds_only_what_depends_on_it(self):
        self.map["jobs"].append({"name": "app-pages", "needs": [], "sections": [self.top], "gaps": []})
        self.map["jobs"][0]["gaps"] = [{"question": "Which colour?", "owner": "design"}]
        self.assertEqual(self.state(), ("NEXT", "app-pages"))
        kind, said = self.state("app-pages")
        self.assertEqual(kind, "OWNER")
        self.assertIn("Which colour?", said)

    def test_never_built_while_something_waits_for_the_owner(self):
        del self.map["not_software"][self.prices]
        self.map["owner"][self.prices] = "what does it cost?"
        kind, said = self.state("app-notes", "app-search")
        self.assertEqual(kind, "OWNER")
        self.assertIn("what does it cost?", said)


if __name__ == "__main__":
    unittest.main()
