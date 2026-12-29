#!/usr/bin/env python3
"""Signs a store build and sends it to TestFlight or Google Play's internal test. Nothing here goes to the public.

The cloud builds the app without any key (mobile-try.yml, purpose "store"); this runs where the keys are:

    secret run --from /apple --from /google-play -- mobile-store/release.py status
    secret run --from /apple -- mobile-store/release.py ios <folder> [--upload]
    secret run --from /google-play -- mobile-store/release.py android <folder> [--upload]

<folder> holds what the build left: App.zip (and App.entitlements), or app.aab. Without --upload it only signs and
checks. See mobile-store/README.md.
"""

import argparse
import base64
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

APPLE = "https://api.appstoreconnect.apple.com/v1/"
PLAY = "https://androidpublisher.googleapis.com/"
MIN_TARGET_SDK = 36  # Google Play, since 2026-08-31
MIN_IOS_SDK = 26  # App Store Connect, since 2026-04-28


# Only https, and no redirects: a token never goes to another address, and an answer cannot name a local file.
WEB = urllib.request.OpenerDirector()
for part in (urllib.request.HTTPSHandler, urllib.request.HTTPErrorProcessor, urllib.request.HTTPDefaultErrorHandler):
    WEB.add_handler(part())


class Stop(Exception):
    """Something the person who runs this has to know or do."""


def http(url, token=None, method="GET", data=None, headers=None, timeout=60):
    if not url.startswith("https://"):
        raise Stop(f"{url.split(':')[0]} is not https")
    head = dict(headers or {})
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        head.setdefault("Content-Type", "application/json")
    if token:
        head["Authorization"] = f"Bearer {token}"
    try:
        with WEB.open(urllib.request.Request(url, data, head, method=method), timeout=timeout) as answer:
            raw = answer.read()
    except urllib.error.HTTPError as error:
        raise Stop(f"{method} {url.split('?')[0]}: {error.code} {message(error.read())}") from None
    return json.loads(raw) if raw[:1] in (b"{", b"[") else {}


def message(raw: bytes) -> str:
    try:
        found = json.loads(raw)
    except ValueError:
        return raw[:200].decode(errors="replace")
    errors = found.get("errors") or found.get("error")
    if isinstance(errors, list):
        return "; ".join(str(e.get("detail") or e.get("title")) for e in errors)
    if isinstance(errors, dict):
        return str(errors.get("message"))
    return f"{errors}: {found.get('error_description', '')}"


def need(name: str) -> str:
    value = os.environ.get(name, "")
    if not value or value == "REPLACE_ME":
        raise Stop(f"{name} is missing: start this through `secret run` as the help text shows")
    return value


def run(*command, **options) -> str:
    done = subprocess.run([str(c) for c in command], capture_output=True, text=True, **options)
    if done.returncode:
        raise Stop(f"{Path(str(command[0])).name} failed: {(done.stderr or done.stdout).strip()[-600:]}")
    return done.stdout


# --- Apple -----------------------------------------------------------------------------------------------------------


class AppStore:
    def __init__(self):
        key = need("APP_STORE_CONNECT_KEY_CONTENT")
        self.key = key if "BEGIN" in key else base64.b64decode(key).decode()
        self.made = 0.0
        self.saved = ""

    def token(self) -> str:
        import jwt

        now = int(time.time())
        if now - self.made > 600:
            claims = {"iss": need("APP_STORE_CONNECT_ISSUER_ID"), "iat": now, "exp": now + 1100, "aud": "appstoreconnect-v1"}
            self.saved = jwt.encode(claims, self.key, algorithm="ES256", headers={"kid": need("APP_STORE_CONNECT_KEY_ID")})
            self.made = now
        return self.saved

    def get(self, path, **query):
        return http(APPLE + path + ("?" + urllib.parse.urlencode(query) if query else ""), self.token())

    def send(self, method, path, kind, attributes, relations=None, number=None):
        data = {"type": kind, "attributes": attributes}
        if number:
            data["id"] = number
        if relations:
            data["relationships"] = {
                name: {"data": [{"type": t, "id": i} for t, i in to] if isinstance(to, list) else {"type": to[0], "id": to[1]}}
                for name, to in relations.items()
            }
        return http(APPLE + path, self.token(), method, {"data": data})

    def app(self, bundle):
        rows = [a for a in self.get("apps", **{"filter[bundleId]": bundle})["data"] if a["attributes"]["bundleId"] == bundle]
        return rows[0] if rows else None

    def test_state(self, app, build, version="") -> str:
        query = {"filter[app]": app, "filter[version]": build, "sort": "-uploadedDate", "limit": 1}
        if version:
            query["filter[preReleaseVersion.version]"] = version
        rows = self.get("builds", **query)["data"]
        return self.get(f"builds/{rows[0]['id']}/buildBetaDetail")["data"]["attributes"]["internalBuildState"] if rows else "PROCESSING"

    def profile(self, bundle, serial) -> bytes:
        """The App Store profile of this app for our certificate; made when there is none."""
        rows = [b for b in self.get("bundleIds", **{"filter[identifier]": bundle, "limit": 200})["data"] if b["attributes"]["identifier"] == bundle]
        if not rows:
            raise Stop(f"{bundle} is not registered at Apple: run `release.py register {bundle} \"<name>\"` first")
        certificates = [
            c["id"]
            for c in self.get("certificates", limit=200)["data"]
            if int(c["attributes"]["serialNumber"], 16) == serial
        ]
        if not certificates:
            raise Stop("the saved distribution certificate is no longer in the Apple account")
        name = f"mobile-store {bundle} {certificates[0]}"
        for profile in self.get("profiles", **{"filter[profileType]": "IOS_APP_STORE", "limit": 200})["data"]:
            if profile["attributes"]["name"].startswith(name) and profile["attributes"]["profileState"] == "ACTIVE":
                return base64.b64decode(profile["attributes"]["profileContent"])
        made = self.send(
            # A profile that stopped being valid keeps its name, so each new one gets its own.
            "POST", "profiles", "profiles", {"name": f"{name} {int(time.time())}", "profileType": "IOS_APP_STORE"},
            {"bundleId": ("bundleIds", rows[0]["id"]), "certificates": [("certificates", certificates[0])]},
        )
        print(f"made a profile for {bundle}")
        return base64.b64decode(made["data"]["attributes"]["profileContent"])


def ready(state: str) -> str:
    if state in ("READY_FOR_BETA_TESTING", "IN_BETA_TESTING"):
        return "Ready: testers in the groups that have this build can install it"
    if state == "MISSING_EXPORT_COMPLIANCE":
        return "NOT ready for the testers: answer the encryption question for this build in App Store Connect, TestFlight"
    return f"Not ready for the testers yet ({state}): look again with `status`"


def rights(profile: dict, wanted: dict, team: str, bundle: str) -> dict:
    """The rights signed into the app: what every app needs, and what the project asks for if Apple allows it."""

    allowed = profile["Entitlements"]
    # Older accounts have apps whose prefix is not the team's number.
    prefix, _, name = allowed["application-identifier"].partition(".")
    if name != bundle:
        raise Stop(f"the profile is for {name}, the app is {bundle}")

    def fill(value):
        if isinstance(value, str):
            value = value.replace("$(AppIdentifierPrefix)", f"{prefix}.").replace("$(TeamIdentifierPrefix)", f"{team}.")
            return value.replace("$(CFBundleIdentifier)", bundle).replace("$(PRODUCT_BUNDLE_IDENTIFIER)", bundle)
        return [fill(v) for v in value] if isinstance(value, list) else value

    result = {
        "application-identifier": f"{prefix}.{bundle}",
        "com.apple.developer.team-identifier": team,
        "get-task-allow": False,
        "keychain-access-groups": [f"{prefix}.{bundle}"],
    }
    if allowed.get("beta-reports-active"):
        result["beta-reports-active"] = True
    for name, value in wanted.items():
        if name == "get-task-allow":
            continue
        if name not in allowed:
            raise Stop(f"the app asks for {name}, which is off for {bundle} at Apple: turn that capability on first")
        # Development or production is the store's answer, not the project's.
        if name == "com.apple.developer.icloud-container-environment":
            result[name] = "Production"
        else:
            result[name] = allowed[name] if name == "aps-environment" else fill(value)
    return result


def check_ios(info: dict, contents: list[str]):
    if info.get("CFBundleSupportedPlatforms") != ["iPhoneOS"]:
        raise Stop("this build is for the simulator: build it with purpose=store")
    sdk = int(re.match(r"\d+", info.get("DTPlatformVersion", "0")).group())
    if sdk < MIN_IOS_SDK:
        raise Stop(f"built with the iOS {sdk} SDK; App Store Connect takes {MIN_IOS_SDK} or newer")
    if any(".appex/" in name for name in contents):
        raise Stop("the app has an extension, which needs its own profile: not supported yet")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", info["CFBundleIdentifier"]):
        raise Stop(f"{info['CFBundleIdentifier']} is not a name Apple takes")
    if not (info.get("CFBundleIcons") or info.get("CFBundleIconName")):
        raise Stop("the app has no icon: App Store Connect refuses it")


def sign_ios(folder: Path, build: str, store: AppStore, work: Path) -> tuple[Path, dict]:
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, pkcs12

    run("unzip", "-q", folder / "App.zip", "-d", work / "raw")
    app = next((work / "raw").glob("*.app"))
    plist = app / "Info.plist"
    # An iPhone app has no links; one in a downloaded file could point outside the work folder.
    if app.is_symlink() or any(p.is_symlink() for p in app.rglob("*")):
        raise Stop("the app holds a symbolic link")
    info = plistlib.loads(plist.read_bytes())
    check_ios(info, [str(p.relative_to(app)) + ("/" if p.is_dir() else "") for p in app.rglob("*")])
    bundle = info["CFBundleIdentifier"]
    if build:
        info["CFBundleVersion"] = build
        plist.write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))

    p12 = base64.b64decode(need("IOS_DISTRIBUTION_CERTIFICATE_BASE64"))
    private, certificate, _ = pkcs12.load_key_and_certificates(p12, need("IOS_DISTRIBUTION_CERTIFICATE_PASSWORD").encode())
    signed_profile = store.profile(bundle, certificate.serial_number)
    (app / "embedded.mobileprovision").write_bytes(signed_profile)
    (work / "profile").write_bytes(signed_profile)
    profile = plistlib.loads(run("openssl", "smime", "-verify", "-noverify", "-inform", "der", "-in", work / "profile").encode())
    wanted = folder / "App.entitlements"
    asked = plistlib.loads(wanted.read_bytes()) if wanted.exists() else {}
    team = profile["TeamIdentifier"][0]
    (work / "rights.plist").write_bytes(plistlib.dumps(rights(profile, asked, team, bundle)))

    # rcodesign cannot read the newer encryption of the saved file, so it gets the key as it is, in the work folder
    # that only this user can read, and only while it signs.
    pem = work / "key.pem"
    pem.write_bytes(private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()) + certificate.public_bytes(Encoding.PEM))
    try:
        run(tool("rcodesign"), "sign", "--pem-file", pem, "--entitlements-xml-file", work / "rights.plist", app)
    finally:
        pem.unlink()
    if not (app / "_CodeSignature/CodeResources").exists():
        raise Stop("the signature is missing")
    (work / "Payload").mkdir()
    app.rename(work / "Payload" / app.name)
    ipa = folder / "app.ipa"
    ipa.unlink(missing_ok=True)
    run("zip", "-qry", ipa, "Payload", cwd=work)
    print(f"signed {bundle} {info['CFBundleShortVersionString']} ({info['CFBundleVersion']}), {ipa.stat().st_size / 1e6:.1f} MB")
    if "ITSAppUsesNonExemptEncryption" not in info:
        print("note: the app does not say whether it uses its own encryption: App Store Connect asks once per build")
    return ipa, info


def upload_ios(ipa: Path, info: dict, store: AppStore):
    app = store.app(info["CFBundleIdentifier"])
    if not app:
        raise Stop(
            f"App Store Connect has no app for {info['CFBundleIdentifier']}: make it once on the website "
            "(Apps, +, New App), because Apple's API cannot"
        )
    size, data = ipa.stat().st_size, ipa.read_bytes()
    upload = store.send(
        "POST", "buildUploads", "buildUploads",
        {"cfBundleShortVersionString": info["CFBundleShortVersionString"], "cfBundleVersion": info["CFBundleVersion"], "platform": "IOS"},
        {"app": ("apps", app["id"])},
    )["data"]["id"]
    file = store.send(
        "POST", "buildUploadFiles", "buildUploadFiles",
        {"assetType": "ASSET", "fileName": ipa.name, "fileSize": size, "uti": "com.apple.ipa"},
        {"buildUpload": ("buildUploads", upload)},
    )["data"]
    for part in file["attributes"]["uploadOperations"]:
        head = {h["name"]: h["value"] for h in part.get("requestHeaders") or []}
        http(part["url"], None, part["method"], data[part["offset"] : part["offset"] + part["length"]], head, 600)
    store.send("PATCH", f"buildUploadFiles/{file['id']}", "buildUploadFiles", {"uploaded": True}, number=file["id"])
    print("uploaded, waiting for Apple")
    for _ in range(120):
        state = store.get(f"buildUploads/{upload}")["data"]["attributes"]["state"]
        if state["state"] == "FAILED":
            raise Stop("Apple refused it: " + "; ".join(e.get("description") or str(e) for e in state.get("errors") or []))
        if state["state"] == "COMPLETE":
            for warning in state.get("warnings") or []:
                print("warning:", warning.get("description") or warning)
            break
        time.sleep(15)
    else:
        raise Stop("Apple is still working on it after 30 minutes: look with `status`")
    groups = [g["attributes"] for g in store.get("betaGroups", **{"filter[app]": app["id"], "limit": 200})["data"]]
    names = [g["name"] for g in groups if g["isInternalGroup"] and g.get("hasAccessToAllBuilds")]
    print("Apple took the build.", f"TestFlight groups that get it: {', '.join(names)}" if names else
          "No internal group gets new builds by itself: add it to a group in App Store Connect, TestFlight")
    print(ready(store.test_state(app["id"], info["CFBundleVersion"], info["CFBundleShortVersionString"])))


# --- Google ----------------------------------------------------------------------------------------------------------


class Play:
    def __init__(self):
        import jwt

        raw = need("GOOGLE_PLAY_JSON_KEY")
        key = json.loads(raw if raw.lstrip().startswith("{") else base64.b64decode(raw))
        now = int(time.time())
        claims = {"iss": key["client_email"], "scope": "https://www.googleapis.com/auth/androidpublisher",
                  "aud": key["token_uri"], "iat": now, "exp": now + 3000}
        form = {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": jwt.encode(claims, key["private_key"], algorithm="RS256")}
        try:
            self.token = http(key["token_uri"], None, "POST", urllib.parse.urlencode(form).encode(),
                              {"Content-Type": "application/x-www-form-urlencoded"})["access_token"]
        except Stop as error:
            raise Stop(f"Google refuses the saved key: {error}. See \"The Google key\" in mobile-store/README.md") from None

    def edits(self, package, method, path="", data=None):
        return http(f"{PLAY}androidpublisher/v3/applications/{package}/edits{path}", self.token, method, data)

    def tracks(self, package):
        edit = self.edits(package, "POST", data={})["id"]
        try:
            return self.edits(package, "GET", f"/{edit}/tracks").get("tracks", [])
        finally:
            self.edits(package, "DELETE", f"/{edit}")

    def upload(self, package, bundle: Path) -> str:
        edit = self.edits(package, "POST", data={})["id"]
        # A commit also sends whatever else waits in Play Console: only for an app that is on no other track.
        tracks = self.edits(package, "GET", f"/{edit}/tracks").get("tracks", [])
        others = [t["track"] for t in tracks if t["track"] != "internal" and t.get("releases")]
        if others:
            raise Stop(
                f"{package} is also on {', '.join(others)}, and Google sends all waiting changes at once: "
                "upload app-signed.aab in Play Console instead"
            )
        address = f"{PLAY}upload/androidpublisher/v3/applications/{package}/edits/{edit}/bundles?uploadType=media"
        sent = http(address, self.token, "POST", bundle.read_bytes(), {"Content-Type": "application/octet-stream"}, 900)
        for status in ("completed", "draft"):
            release = {"versionCodes": [str(sent["versionCode"])], "status": status}
            self.edits(package, "PUT", f"/{edit}/tracks/internal", {"track": "internal", "releases": [release]})
            try:
                self.edits(package, "POST", f"/{edit}:commit?changesInReviewBehavior=ERROR_IF_IN_REVIEW")
                return status
            except Stop as error:
                # Until the app's first set-up in Play Console is finished, Google takes drafts only.
                if status == "draft" or "draft" not in str(error):
                    raise
        raise AssertionError


def manifest_facts(xml: str) -> dict:
    def pick(name):
        found = re.search(rf'\b(?:android:)?{name}="([^"]*)"', xml)
        return found.group(1) if found else ""

    return {
        "package": re.search(r'<manifest[^>]*\bpackage="([^"]+)"', xml, re.S).group(1),
        "code": int(pick("versionCode") or 0),
        "name": pick("versionName"),
        "target": int(pick("targetSdkVersion") or 0),
        "debuggable": pick("debuggable") == "true",
    }


def check_android(facts: dict):
    if facts["debuggable"]:
        raise Stop("this is a debug build")
    if facts["target"] < MIN_TARGET_SDK:
        raise Stop(f"{facts['package']} targets Android API {facts['target']}; Google Play takes {MIN_TARGET_SDK} or newer")


def sign_android(folder: Path, work: Path) -> tuple[Path, dict]:
    xml = run("java", "-jar", tool("bundletool.jar"), "dump", "manifest", "--bundle", folder / "app.aab")
    facts = manifest_facts(xml)
    check_android(facts)
    signed = work / "app-signed.aab"
    shutil.copy(folder / "app.aab", signed)
    # Any test signature of the build goes away first; zip answers 12 when there is none.
    subprocess.run(["zip", "-q", "-d", signed, "META-INF/*.SF", "META-INF/*.RSA", "META-INF/*.EC", "META-INF/MANIFEST.MF"], check=False)
    key = work / "upload.jks"
    key.write_bytes(base64.b64decode(need("ANDROID_KEYSTORE_BASE64")))
    need("ANDROID_KEY_PASSWORD")
    try:
        run("jarsigner", "-sigalg", "SHA256withRSA", "-digestalg", "SHA-256", "-keystore", key, "-storepass:env", "ANDROID_KEY_PASSWORD",
            "-keypass:env", "ANDROID_KEY_PASSWORD", signed, "upload")
        ours = run("keytool", "-exportcert", "-rfc", "-alias", "upload", "-keystore", key, "-storepass:env", "ANDROID_KEY_PASSWORD")
    finally:
        key.unlink()
    if "jar verified" not in run("jarsigner", "-verify", signed):
        raise Stop("the signature does not verify")
    theirs = run("keytool", "-printcert", "-rfc", "-jarfile", signed)
    if fingerprint(ours) != fingerprint(theirs):
        raise Stop("the bundle carries another key")
    # The last good one stays until this one is checked.
    shutil.copy(signed, folder / "app-signed.new")
    signed = (folder / "app-signed.new").replace(folder / "app-signed.aab")
    print(f"signed {facts['package']} {facts['name']} ({facts['code']}), API {facts['target']}, {signed.stat().st_size / 1e6:.1f} MB")
    return signed, facts


def fingerprint(pem: str) -> str:
    body = re.search(r"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", pem, re.S).group(1)
    return hashlib.sha256(base64.b64decode(body)).hexdigest()


# --- Commands --------------------------------------------------------------------------------------------------------


def tool(name: str) -> str:
    found = shutil.which(name) or str(Path.home() / ".local/share/mobile-store" / name)
    if not Path(found).exists():
        raise Stop(f"{name} is missing: run mobile-store/install-tools.sh")
    return found


def status(packages):
    # Not while an upload to the same Google Play app runs: Google allows one open edit for each account.
    store = AppStore()
    print("App Store Connect")
    for app in store.get("apps", limit=200)["data"]:
        builds = store.get("builds", **{"filter[app]": app["id"], "sort": "-uploadedDate", "limit": 1})["data"]
        last = builds[0]["attributes"] if builds else None
        text = f"build {last['version']}, {last['processingState'].lower()}, until {last['expirationDate'][:10]}" if last else "no build"
        print(f"  {app['attributes']['bundleId']}: {text}{' (expired)' if last and last['expired'] else ''}")
        if last and not last["expired"]:
            print("   ", ready(store.test_state(app["id"], last["version"])))
    print("Google Play")
    play = Play()
    for package in packages:
        try:
            rows = [f"{t['track']} {r.get('name', '')} {r['status']}" for t in play.tracks(package) for r in t.get("releases", [])]
            print(f"  {package}: {'; '.join(rows) or 'no release'}")
        except Stop as error:
            print(f"  {package}: {error}")


def main(arguments):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    look = commands.add_parser("status", help="what both stores have")
    look.add_argument("packages", nargs="*", help="Google Play package names")
    name = commands.add_parser("register", help="register a new iPhone app name at Apple")
    name.add_argument("bundle")
    name.add_argument("title")
    for system in ("ios", "android"):
        send = commands.add_parser(system, help="sign, and with --upload send to the internal testers")
        send.add_argument("folder", type=Path)
        send.add_argument("--upload", action="store_true")
        if system == "android":
            send.add_argument("--nothing-waiting", action="store_true",
                              help="you looked: Play Console, Publishing overview, has no changes waiting for this app")
        else:
            send.add_argument("--build", default="", help="build number, when the build did not set it")
    asked = parser.parse_args(arguments)
    os.umask(0o077)
    if asked.command == "status":
        return status(asked.packages)
    if asked.command == "register":
        made = AppStore().send("POST", "bundleIds", "bundleIds", {"identifier": asked.bundle, "name": asked.title, "platform": "IOS"})
        return print("registered", made["data"]["attributes"]["identifier"])
    with tempfile.TemporaryDirectory(prefix="mobile-store-") as work:
        folder = asked.folder.resolve()
        if asked.command == "ios":
            store = AppStore()
            ipa, info = sign_ios(folder, asked.build, store, Path(work))
            if asked.upload:
                upload_ios(ipa, info, store)
        else:
            if asked.upload and not asked.nothing_waiting:
                raise Stop(
                    "Google sends every change that waits in Play Console together with an upload, also one for the public, "
                    "and its API does not show them. Look at Publishing overview first, then add --nothing-waiting"
                )
            bundle, facts = sign_android(folder, Path(work))
            if asked.upload:
                print("on the internal test track, release status:", Play().upload(facts["package"], bundle))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Stop as stop:
        sys.exit(f"stopped: {stop}")
