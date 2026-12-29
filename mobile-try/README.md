# Mobile try

Builds our public mobile apps for private testing and opens each one on an Android emulator and an iPhone
simulator. It runs on GitHub's machines (free for public repositories), so nobody needs Xcode or Android Studio.
Nothing goes to a store.

```bash
gh workflow run mobile-try.yml -R bookchaowalit/platform-ci-workflows -f apps=goal-tracker,habit-tracker -f platform=all
```

Each app gives these artifacts, kept for 14 days:

| Artifact | What is in it |
|---|---|
| `<id>-android` | `app-phone.apk` for a real phone, `app.apk` for phones and the emulator |
| `<id>-ios` | `App.zip`, an app for the iPhone **simulator**; a real iPhone needs an Apple account |
| `<id>-<system>-screens` | A picture of every tab, and the crash log on Android. Look at them: a run passes when the app stays open, not when every page is right |

The Android files are signed with a key made for that run, so uninstall the old test build before installing a new one.

## Add an app

Add a row to [`apps.json`](apps.json): `id`, `repo` (public only), `kind`, `platforms`, and `tabs`, the labels of the
tabs to open. `ios` is the app's name at Apple when the generated project would get another one. `ios_title` is the name under the icon when Apple
refuses the app's own one. `folder` is for an app that is not at the
root of its repository. A picture `icons/<id>.png` (1024 x 1024, no transparency) becomes the iPhone icon of an app that has no
iPhone project of its own. `build.sh` knows how to build each kind. An app without an `android/` or `ios/` folder gets one from the
framework's own template during the build; the app's repository is not changed.

Private repositories do not belong here: this repository and its artifacts are public.
