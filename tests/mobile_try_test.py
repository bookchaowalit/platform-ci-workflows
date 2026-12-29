"""mobile-try/: the app list, the job matrix and the generated Maestro flow."""

import importlib.util
import json
import re
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1] / "mobile-try"
spec = importlib.util.spec_from_file_location("mobile_try_matrix", KIT / "matrix.py")
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)
APPS = json.loads((KIT / "apps.json").read_text(encoding="utf-8"))


class MobileTryTest(unittest.TestCase):
    def test_every_listed_app_and_system_has_a_build(self):
        build = (KIT / "build.sh").read_text(encoding="utf-8")
        cases = set(re.findall(r"[a-z-]+-(?:android|ios)", " ".join(re.findall(r"^  ([a-z |-]+)\)$", build, re.M))))
        for row in kit.matrix(APPS):
            self.assertIn(f"{row['kind']}-{row['platform']}", cases, row["id"])

    def test_generated_projects_have_a_package_name(self):
        for app in APPS:
            if app["kind"] in ("react-native", "capacitor", "swiftui"):
                self.assertTrue(app.get("package"), app["id"])

    def test_picks_apps_and_system(self):
        rows = kit.matrix(APPS, "goal-tracker, mind-space", "ios")
        self.assertEqual([(r["id"], r["platform"]) for r in rows], [("goal-tracker", "ios"), ("mind-space", "ios")])

    def test_a_store_build_uses_a_mac_with_the_sdk_apple_asks_for(self):
        self.assertEqual(kit.matrix(APPS, "goal-tracker", "ios", "store")[0]["runner"], "macos-26")
        self.assertEqual(kit.matrix(APPS, "goal-tracker", "ios")[0]["runner"], "macos-15")

    def test_an_app_can_live_in_a_folder_and_bring_an_icon_from_here(self):
        rows = {row["id"]: row for row in kit.matrix(APPS, "kinetik,mind-space", "ios", "store")}
        self.assertEqual((rows["kinetik"]["folder"], rows["kinetik"]["icon"]), ("mobile", ""))
        self.assertEqual(rows["kinetik"]["runner"], "macos-26")
        self.assertEqual((rows["mind-space"]["folder"], rows["mind-space"]["icon"]), (".", "mind-space.png"))

    def test_refuses_an_unknown_app_or_an_empty_choice(self):
        for wanted, platform in (("goal-traker", "all"), (",", "all"), ("mind-space", "android")):
            with self.assertRaises(ValueError):
                kit.matrix(APPS, wanted, platform)

    def test_tab_pattern_fits_each_framework_and_not_a_longer_heading(self):
        tab = re.compile(kit.pattern("Goals"), re.S)
        for text in ("Goals", "Goals\nTab 1 of 3", "Goals, tab, 1 of 3"):
            self.assertTrue(tab.fullmatch(text), text)
        self.assertFalse(tab.fullmatch("Goals done"))

    def test_flow_opens_every_tab_and_keeps_a_picture(self):
        flow = kit.flow("a.b", ["Today", "All habits"])
        self.assertEqual(flow.count("tapOn"), 2)
        self.assertIn("takeScreenshot: 2-all-habits", flow)

    def test_a_tab_name_is_matched_literally(self):
        self.assertTrue(re.fullmatch(kit.pattern("Goals (archived)"), "Goals (archived)"))
        self.assertTrue(re.fullmatch(kit.pattern("All habits"), "All habits, tab, 2 of 3"))


if __name__ == "__main__":
    unittest.main()
