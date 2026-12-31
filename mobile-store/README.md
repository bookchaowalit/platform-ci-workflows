# Mobile store

Sends an app to the people who test it on a real phone: TestFlight's internal testers on iPhone, the internal test track
on Google Play. It never sends anything to the public; that step stays in the stores' own websites.

The work is split so that the keys stay in one place:

1. **Build** in the cloud, without any key ([`mobile-try.yml`](../.github/workflows/mobile-try.yml), purpose `store`):
   an unsigned iPhone app or Android bundle.
2. **Sign and send** where the keys are (Linux is enough): [`release.py`](release.py).

```bash
# 1. build (number: year, month, day and hour; a second build in the same hour needs its own, -f build=...)
gh workflow run mobile-try.yml -R bookchaowalit/platform-ci-workflows -f apps=portfolio -f platform=ios -f purpose=store
gh run download <run> -R bookchaowalit/platform-ci-workflows -n portfolio-ios-store -D out/portfolio-ios

# 2. sign and look; add --upload to send it to the internal testers (Android also asks for --nothing-waiting)
secret run --from /apple -- mobile-store/release.py ios out/portfolio-ios
secret run --from /google-play -- mobile-store/release.py android out/portfolio-android

# what both stores have now
secret run --from /apple --from /google-play -- mobile-store/release.py status <Google Play package>...
```

Once per machine: `mobile-store/install-tools.sh` (Java, `python3-jwt` and `python3-cryptography` come from the system).

## Before the first upload of an app

| | Apple | Google |
|---|---|---|
| Register the name | `release.py register <bundle id> "<name>"` | by itself, with the first bundle |
| Make the app, once, on the website | App Store Connect: Apps, +, New App | Play Console: Create app |
| First upload | `release.py ios ... --upload` | by hand: Test and release, Internal testing, Create new release, with `app-signed.aab` |
| Testers | up to 100 people of the team, no review | up to 100 e-mail addresses |
| How long | a build works for 90 days | no end |

The stores' APIs cannot make an app. A name is final once a build is uploaded.

## What it checks

- iPhone: a device build, the iOS 26 SDK or newer, an icon, no extensions (they need their own profile: not supported
  yet), and that every right the project asks for is on at Apple. The App Store profile is made when it is missing.
- Google sends every change that waits in Play Console together with an upload. An app on any other track is refused,
  and `--nothing-waiting` says that you looked at Publishing overview, because the API does not show what waits.
- Not while an upload runs: `status` for the same Google Play app, because Google allows one open edit.
- Android: not a debug build, Android API 36 or newer, and that the bundle carries our upload key.

## The keys

| Folder | Names |
|---|---|
| `/apple` | `APP_STORE_CONNECT_KEY_ID`, `_ISSUER_ID`, `_KEY_CONTENT`; `IOS_DISTRIBUTION_CERTIFICATE_BASE64`, `_PASSWORD` |
| `/google-play` | `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEY_PASSWORD`, `GOOGLE_PLAY_JSON_KEY` |

The key files exist only while a build is signed, in a folder only the user can read.

### The Google key

`GOOGLE_PLAY_JSON_KEY` belongs to a service account. When Google answers `account not found`, that account is gone:

1. Google Cloud console, project `bookchaowalit-mobile`: enable "Google Play Android Developer API", then IAM, Service
   accounts, Create. No project role is needed. Open it, Keys, Add key, JSON.
2. Play Console, Users and permissions, Invite new users: the service account's address. Give it only "View app
   information" and "Release apps to testing tracks", not production.
3. Store the file as `/google-play` `GOOGLE_PLAY_JSON_KEY` and delete the download.

Private apps do not belong in this public repository: build them in their own repository and give `release.py` the folder.
