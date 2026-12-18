import unittest
from report import changed_lines, js_events, python_events, report


class CoverageTest(unittest.TestCase):
    def test_diff(self):
        diff = "+++ b/foo.py\n@@ -1 +2 @@\n@@ -4,0 +5,2 @@\n@@ -8 +9,0 @@"
        self.assertEqual(changed_lines(diff), {"foo.py": {2, 5, 6}})

    def result_for(self, changed, missed=""):
        return report(changed, {
            "Python": python_events({"a.py": dict(
                executed_lines=[1, 2, 3, 4], missing_lines=[], excluded_lines=[],
                executed_branches=[[1, 2], [1, 3], [2, 3], [2, 4]], missing_branches=[])}),
            "JS": js_events("SF:b.js\nDA:1,0\nBRDA:1,0,0,-\n" + missed),
        })

    def test_weighted_threshold_and_independent_failures(self):
        changed = {"a.py": {1, 2, 3, 4}, "b.js": {1}}
        summary, passed = self.result_for(changed)
        self.assertTrue(passed)
        self.assertIn("80.00% (4/5)", summary)
        self.assertFalse(self.result_for(changed, "BRDA:1,0,1,0")[1])

        changed["b.js"].add(2)
        self.assertFalse(self.result_for(changed, "DA:2,0")[1])

    def test_no_measurable_changes(self):
        summary, passed = self.result_for({})
        self.assertTrue(passed)
        self.assertIn("N/A | N/A", summary)
