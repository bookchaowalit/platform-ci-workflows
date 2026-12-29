"""mobile-store/release.py: the checks before a build is signed, and what is signed into it."""

import importlib.util
import json
import os
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mobile_store_release", ROOT / "mobile-store/release.py")
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)

PROFILE = {"Entitlements": {"application-identifier": "TEAM.a.b", "beta-reports-active": True, "aps-environment": "production"}}
IPHONE = {
    "CFBundleSupportedPlatforms": ["iPhoneOS"],
    "DTPlatformVersion": "26.2",
    "CFBundleIdentifier": "com.example.app",
    "CFBundleIcons": {"CFBundlePrimaryIcon": {}},
}


class RightsTest(unittest.TestCase):
    def test_every_app_gets_the_basic_rights(self):
        found = kit.rights(PROFILE, {}, "TEAM", "a.b")
        self.assertEqual(found["application-identifier"], "TEAM.a.b")
        self.assertIs(found["get-task-allow"], False)
        self.assertEqual(found["keychain-access-groups"], ["TEAM.a.b"])
        self.assertNotIn("aps-environment", found)

    def test_notices_use_the_store_value_not_the_projects(self):
        found = kit.rights(PROFILE, {"aps-environment": "development", "get-task-allow": True}, "TEAM", "a.b")
        self.assertEqual(found["aps-environment"], "production")
        self.assertIs(found["get-task-allow"], False)

    def test_fills_in_the_names(self):
        wanted = {"keychain-access-groups": ["$(AppIdentifierPrefix)$(CFBundleIdentifier)"]}
        allowed = {"Entitlements": {**PROFILE["Entitlements"], "keychain-access-groups": ["TEAM.*"]}}
        self.assertEqual(kit.rights(allowed, wanted, "TEAM", "a.b")["keychain-access-groups"], ["TEAM.a.b"])

    def test_icloud_is_the_real_one_in_a_store_build(self):
        name = "com.apple.developer.icloud-container-environment"
        allowed = {"Entitlements": {**PROFILE["Entitlements"], name: ["Production"]}}
        self.assertEqual(kit.rights(allowed, {name: "Development"}, "TEAM", "a.b")[name], "Production")

    def test_an_older_app_keeps_its_own_prefix(self):
        old = {"Entitlements": {"application-identifier": "OLD.a.b"}}
        found = kit.rights(old, {}, "TEAM", "a.b")
        self.assertEqual((found["application-identifier"], found["com.apple.developer.team-identifier"]), ("OLD.a.b", "TEAM"))

    def test_refuses_a_right_that_is_off_and_a_foreign_profile(self):
        with self.assertRaisesRegex(kit.Stop, "healthkit"):
            kit.rights(PROFILE, {"com.apple.developer.healthkit": True}, "TEAM", "a.b")
        with self.assertRaises(kit.Stop):
            kit.rights(PROFILE, {}, "TEAM", "a.c")


class CheckTest(unittest.TestCase):
    def test_takes_a_device_build(self):
        kit.check_ios(IPHONE, ["Info.plist"])

    def test_refuses_what_apple_would_refuse(self):
        for change, contents in (
            ({"CFBundleSupportedPlatforms": ["iPhoneSimulator"]}, []),
            ({"DTPlatformVersion": "18.5"}, []),
            ({"CFBundleIdentifier": "com.example.my_app"}, []),
            ({"CFBundleIcons": {}}, []),
            ({}, ["PlugIns/Share.appex/Info.plist"]),
        ):
            with self.assertRaises(kit.Stop, msg=str(change or contents)):
                kit.check_ios({**IPHONE, **change}, contents)

    def test_reads_the_android_manifest(self):
        xml = """<manifest xmlns:android="http://x" android:versionCode="26122905" android:versionName="1.2" package="a.b">
          <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="36"/><application android:label="x"/></manifest>"""
        facts = kit.manifest_facts(xml)
        self.assertEqual((facts["package"], facts["code"], facts["name"], facts["target"]), ("a.b", 26122905, "1.2", 36))
        kit.check_android(facts)
        for change in ({"target": 35}, {"debuggable": True}):
            with self.assertRaises(kit.Stop):
                kit.check_android({**facts, **change})


class MessageTest(unittest.TestCase):
    def test_says_when_the_testers_cannot_install_yet(self):
        self.assertIn("can install it", kit.ready("IN_BETA_TESTING"))
        self.assertIn("encryption question", kit.ready("MISSING_EXPORT_COMPLIANCE"))
        self.assertIn("Not ready", kit.ready("PROCESSING"))

    def test_only_https(self):
        for url in ("file:///etc/hosts", "http://example.com/"):
            with self.assertRaisesRegex(kit.Stop, "not https"):
                kit.http(url)

    def test_reads_both_stores_errors(self):
        self.assertEqual(kit.message(json.dumps({"errors": [{"detail": "no"}, {"title": "bad"}]}).encode()), "no; bad")
        self.assertEqual(kit.message(b'{"error": {"message": "draft"}}'), "draft")
        self.assertIn("account not found", kit.message(b'{"error": "invalid_grant", "error_description": "account not found"}'))

    def test_a_missing_key_is_named_not_shown(self):
        with mock.patch.dict(os.environ, {"SOME_KEY": "REPLACE_ME"}), self.assertRaisesRegex(kit.Stop, "SOME_KEY is missing"):
            kit.need("SOME_KEY")


class PlayTest(unittest.TestCase):
    def test_an_upload_needs_a_look_at_play_console(self):
        with mock.patch.object(kit, "sign_android") as sign, self.assertRaisesRegex(kit.Stop, "Publishing overview"):
            kit.main(["android", ".", "--upload"])
        sign.assert_not_called()

    def play(self, answers):
        play = kit.Play.__new__(kit.Play)
        play.token = "t"
        play.calls = []
        play.tracks_now = [{"track": "internal", "releases": [{"status": "completed"}]}, {"track": "production"}]

        def edits(package, method, path="", data=None):
            play.calls.append((method, path, data))
            if ":commit" in path and (error := answers.pop(0)):
                raise kit.Stop(error)
            return {"id": "e", "tracks": play.tracks_now}

        play.edits = edits
        return play

    def send(self, answers):
        play = self.play(answers)
        with mock.patch.object(kit, "http", return_value={"versionCode": 7}):
            return play, play.upload("a.b", Path(__file__))

    def test_only_ever_the_internal_track(self):
        play, status = self.send([None])
        self.assertEqual(status, "completed")
        self.assertEqual([p for m, p, _ in play.calls if m == "PUT"], ["/e/tracks/internal"])

    def test_an_app_that_is_also_elsewhere_is_left_alone(self):
        play = self.play([None])
        play.tracks_now = [{"track": "production", "releases": [{"status": "completed"}]}]
        with mock.patch.object(kit, "http") as sent, self.assertRaisesRegex(kit.Stop, "also on production"):
            play.upload("a.b", Path(__file__))
        sent.assert_not_called()

    def test_an_app_that_is_not_set_up_gets_a_draft(self):
        _, status = self.send(["Only releases with status draft may be created on draft app.", None])
        self.assertEqual(status, "draft")

    def test_another_error_is_not_tried_again(self):
        with self.assertRaisesRegex(kit.Stop, "wrong key"):
            self.send(["wrong key"])


if __name__ == "__main__":
    unittest.main()
