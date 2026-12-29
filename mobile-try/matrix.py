"""Turns apps.json into the job matrix of mobile-try.yml: one entry per app and system.

Usage: matrix.py [all|id,id...] [all|android|ios] [try|store]
       matrix.py flow <app id> <tabs as JSON>     prints the Maestro flow that opens every tab
"""

import json
import re
import sys
from pathlib import Path

ICONS = Path(__file__).parent / "icons"
KINDS = {"flutter", "expo", "react-native", "capacitor", "nativescript", "maui", "compose", "swiftui"}


def matrix(apps: list[dict], wanted: str = "all", platform: str = "all", purpose: str = "try") -> list[dict]:
    # App Store Connect takes builds of the iOS 26 SDK or newer, which macos-15 does not use.
    mac = "macos-26" if purpose == "store" else "macos-15"
    ids = [app["id"] for app in apps]
    if len(set(ids)) != len(ids):
        raise ValueError("two apps have the same id")
    names = ids if wanted == "all" else [name.strip() for name in wanted.split(",") if name.strip()]
    unknown = sorted(set(names) - set(ids))
    if unknown or not names:
        raise ValueError(f"unknown app: {', '.join(unknown) or '(none named)'}; known: {', '.join(ids)}")
    rows = []
    for app in apps:
        if app["kind"] not in KINDS:
            raise ValueError(f"{app['id']}: unknown kind {app['kind']}")
        if app["id"] not in names:
            continue
        for system in app["platforms"]:
            if platform in ("all", system):
                rows.append(
                    {
                        "id": app["id"],
                        "repo": app["repo"],
                        "kind": app["kind"],
                        "platform": system,
                        "runner": "ubuntu-24.04" if system == "android" else app.get("macos", mac),
                        "flutter": app.get("flutter", ""),
                        "package": app.get("package", ""),
                        "name": app.get("name", ""),
                        "ios": app.get("ios", ""),
                        "ios_title": app.get("ios_title", ""),
                        "folder": app.get("folder", "."),
                        "icon": f"{app['id']}.png" if (ICONS / f"{app['id']}.png").exists() else "",
                        "tabs": json.dumps(app["tabs"], ensure_ascii=False),
                    }
                )
    if not rows:
        raise ValueError(f"nothing to do for {wanted} on {platform}")
    return rows


def pattern(tab: str) -> str:
    # Flutter reads a tab as "Goals\nTab 1 of 3", React Native as "Goals, tab, 1 of 3".
    return rf"{re.escape(tab)}(\s*Tab .*|, tab.*)?"


def flow(app_id: str, tabs: list[str]) -> str:
    """A Maestro flow: open the app, then every tab, with a picture of each screen."""
    lines = [f"appId: {app_id}", "---", "- launchApp:", "    clearState: true"]
    if tabs:
        lines += ["- extendedWaitUntil:", "    visible: " + json.dumps(pattern(tabs[-1])), "    timeout: 120000"]
    else:
        lines += ["- waitForAnimationToEnd:", "    timeout: 20000"]
    lines += ["- waitForAnimationToEnd:", "    timeout: 5000", "- takeScreenshot: 0-open"]
    for number, tab in enumerate(tabs, 1):
        lines += [
            "- tapOn: " + json.dumps(pattern(tab)),
            # A slow cloud machine can stand still before the new tab is drawn: wait 3 seconds in any case.
            "- extendedWaitUntil:",
            "    visible: no-such-text-just-wait",
            "    timeout: 3000",
            "    optional: true",
            "- waitForAnimationToEnd:",
            "    timeout: 5000",
            f"- takeScreenshot: {number}-{tab.lower().replace(' ', '-')}",
        ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    if sys.argv[1:2] == ["flow"]:
        print(flow(sys.argv[2], json.loads(sys.argv[3])), end="")
    else:
        listed = json.loads((Path(__file__).parent / "apps.json").read_text(encoding="utf-8"))
        print(json.dumps({"include": matrix(listed, *sys.argv[1:4])}, ensure_ascii=False))
