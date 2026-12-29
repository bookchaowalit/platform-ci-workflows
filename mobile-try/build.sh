#!/usr/bin/env bash
# Builds one app for private testing. Run in the app's checkout:
#   KIND=flutter PLATFORM=android OUT=<folder> build.sh
# Leaves app.apk (phones and emulator) and app-phone.apk (real phones only) in $OUT, or App.app for the iPhone
# simulator. Missing native projects are generated here and thrown away with the checkout; the app's own
# repository is not changed.
#
# With STORE=1 it leaves what a store takes instead, not signed: app.aab, or App.app for a real iPhone and the
# project's App.entitlements. BUILD is then the build number. mobile-store/release.py signs and uploads them.
# ICON is a picture for an iPhone project that is generated here and would get its framework's logo (icons/<id>.png).
set -euo pipefail

: "${KIND:?}" "${PLATFORM:?}" "${OUT:?}"
PACKAGE="${PACKAGE:-}"
NAME="${NAME:-}"
STORE="${STORE:-}"
export BUILD="${BUILD:-1}" CI=1
mkdir -p "$OUT"

# A key made for this run only: enough to install a test build, useless for a store.
KEYSTORE="$OUT/test.keystore"
make_key() {
  [ -f "$KEYSTORE" ] || keytool -genkeypair -keystore "$KEYSTORE" -storepass android -keypass android -alias test \
    -keyalg RSA -keysize 2048 -validity 3650 -dname "CN=Private test build" 2> /dev/null
}

# Package servers sometimes refuse a busy cloud machine for a moment: try once more, only for that kind of failure.
twice() {
  local log="$OUT/build.log"
  if "$@" 2>&1 | tee "$log"; then return 0; fi
  grep -qE 'status code (429|5[0-9][0-9])|already exists in file system|Connection reset|Read timed out' "$log" || return 1
  echo "Download problem, trying again in 45 seconds"
  rm -rf "$HOME/Library/Caches/org.swift.swiftpm/artifacts"
  sleep 45
  "$@"
}

keep_apk() { cp "$1" "$OUT/app.apk"; }
keep_aab() { cp "$1" "$OUT/app.aab"; }
set_version_code() { perl -pi -e 's/(versionCode\s*=?\s*)\d+/$1$ENV{BUILD}/' "$1"; }
keep_app() {
  rm -rf "$OUT/App.app"
  ditto "$1" "$OUT/App.app"
}

# One picture is enough: Xcode makes the other sizes.
ios_icon() { # the .appiconset folder
  [ -n "${ICON:-}" ] || return 0
  rm -rf "$1"
  mkdir -p "$1"
  cp "$ICON" "$1/icon.png"
  echo '{"images":[{"filename":"icon.png","idiom":"universal","platform":"ios","size":"1024x1024"}],"info":{"author":"xcode","version":1}}' > "$1/Contents.json"
}

xcode_app() { # workspace, scheme
  local from=(-workspace "$1")
  # A project without other parts has no workspace of its own until Xcode opens it.
  [ -d "$1" ] || from=(-project "${1%/project.xcworkspace}")
  # The fmt library of older React Native versions does not compile in Xcode 26 with its compile-time checks on.
  if [ -d ios/Pods/fmt ]; then
    find ios/Pods/fmt -name '*.h' -exec perl -pi -e \
      's/define FMT_CONSTEVAL consteval/define FMT_CONSTEVAL/; s/define FMT_HAS_CONSTEVAL/define FMT_NO_CONSTEVAL/; s/define FMT_USE_CONSTEVAL 1/define FMT_USE_CONSTEVAL 0/' {} +
  fi
  if [ -n "$STORE" ]; then
    xcodebuild "${from[@]}" -scheme "$2" -configuration Release -sdk iphoneos \
      -destination 'generic/platform=iOS' -derivedDataPath build-ios CODE_SIGNING_ALLOWED=NO -quiet
    keep_app "$(find build-ios/Build/Products/Release-iphoneos -maxdepth 1 -name '*.app' | head -1)"
    return
  fi
  xcodebuild "${from[@]}" -scheme "$2" -configuration Release -sdk iphonesimulator \
    -destination 'generic/platform=iOS Simulator' -derivedDataPath build-ios \
    ARCHS=arm64 ONLY_ACTIVE_ARCH=NO CODE_SIGNING_ALLOWED=NO -quiet
  keep_app "$(find build-ios/Build/Products/Release-iphonesimulator -maxdepth 1 -name '*.app' | head -1)"
}

# Some lock files keep Expo's own modules inside node_modules/expo, where the native build does not look. Without
# expo-file-system no font file can be opened, and every icon in the app stays empty.
expo_modules() {
  local module
  for module in expo-file-system expo-keep-awake; do
    if [ -d "node_modules/expo/node_modules/$module" ] && [ ! -d "node_modules/$module" ]; then
      cp -R "node_modules/expo/node_modules/$module" "node_modules/$module"
    fi
  done
}

gradle_release() {
  if [ -n "$STORE" ]; then
    set_version_code android/app/build.gradle
    twice ./android/gradlew -p android bundleRelease -PreactNativeArchitectures=armeabi-v7a,arm64-v8a --console=plain
    keep_aab android/app/build/outputs/bundle/release/app-release.aab
    return
  fi
  twice ./android/gradlew -p android assembleRelease -PreactNativeArchitectures=arm64-v8a,x86_64 --console=plain
  keep_apk android/app/build/outputs/apk/release/app-release.apk
}

case "$KIND-$PLATFORM" in
  flutter-android)
    make_key
    [ -d android ] || flutter create --platforms android --org com.bookchaowalit .
    printf 'storeFile=%s\nstorePassword=android\nkeyPassword=android\nkeyAlias=test\n' "$KEYSTORE" > android/key.properties
    flutter pub get --enforce-lockfile
    if [ -n "$STORE" ]; then
      twice flutter build appbundle --release --build-number "$BUILD"
      keep_aab build/app/outputs/bundle/release/app-release.aab
    else
      twice flutter build apk --release --target-platform android-arm64,android-x64
      keep_apk build/app/outputs/flutter-apk/app-release.apk
    fi
    ;;
  flutter-ios)
    flutter pub get --enforce-lockfile
    [ -d ios ] || flutter create --platforms ios --org com.bookchaowalit .
    ios_icon ios/Runner/Assets.xcassets/AppIcon.appiconset
    if [ -n "$STORE" ]; then
      flutter build ios --release --no-codesign --build-number "$BUILD"
      keep_app build/ios/iphoneos/Runner.app
    else
      flutter build ios --simulator --debug
      keep_app build/ios/iphonesimulator/Runner.app
    fi
    ;;
  expo-android)
    npm ci
    expo_modules
    npx expo prebuild --platform android --no-install
    gradle_release
    ;;
  expo-ios)
    npm ci
    expo_modules
    npx expo prebuild --platform ios
    workspace=$(find ios -maxdepth 1 -name '*.xcworkspace' | head -1)
    ios_icon "ios/$(basename "$workspace" .xcworkspace)/Images.xcassets/AppIcon.appiconset"
    xcode_app "$workspace" "$(basename "$workspace" .xcworkspace)"
    ;;
  react-native-android | react-native-ios)
    npm ci
    name=$(node -p "require('./app.json').name")
    version=$(node -p "require('react-native/package.json').version")
    case "$version" in
      0.73.*)
        cli=12.3.7
        # The lock file has a newer release of this library that needs React Native 0.74.
        [ ! -d node_modules/react-native-screens ] || npm install --no-save react-native-screens@3.35.0
        ;;
      *) cli=15.1.3 ;;
    esac
    # A repository without an android/ or ios/ folder gets it from the template of the same version.
    if [ ! -d "$PLATFORM" ]; then
      fresh=$(mktemp -d)
      npx --yes "@react-native-community/cli@$cli" init "$name" --version "$version" --package-name "$PACKAGE" \
        --directory "$fresh/app" --skip-install --skip-git-init
      cp -R "$fresh/app/$PLATFORM" .
    fi
    fonts=node_modules/react-native-vector-icons
    if [ "$PLATFORM" = android ]; then
      if [ -d "$fonts" ]; then
        echo 'apply from: file("../../node_modules/react-native-vector-icons/fonts.gradle")' >> android/app/build.gradle
      fi
      gradle_release
    else
      if [ -d "$fonts" ]; then
        plist="ios/$name/Info.plist"
        /usr/libexec/PlistBuddy -c 'Add :UIAppFonts array' "$plist"
        for font in "$fonts"/Fonts/*.ttf; do
          /usr/libexec/PlistBuddy -c "Add :UIAppFonts: string $(basename "$font")" "$plist"
        done
      fi
      ios_icon "ios/$name/Images.xcassets/AppIcon.appiconset"
      (cd ios && pod install)
      xcode_app "ios/$name.xcworkspace" "$name"
    fi
    ;;
  capacitor-android | capacitor-ios)
    npm ci
    npm run build
    npm install "@capacitor/core@7" "@capacitor/cli@7" "@capacitor/$PLATFORM@7"
    ls capacitor.config.* > /dev/null 2>&1 || npx cap init "$NAME" "$PACKAGE" --web-dir dist
    if [ -d "$PLATFORM" ]; then npx cap sync "$PLATFORM"; else npx cap add "$PLATFORM"; fi
    if [ "$PLATFORM" = android ]; then
      if [ -n "$STORE" ]; then
        gradle_release
      else
        twice ./android/gradlew -p android assembleDebug --console=plain
        keep_apk android/app/build/outputs/apk/debug/app-debug.apk
      fi
    else
      ios_icon ios/App/App/Assets.xcassets/AppIcon.appiconset
      xcode_app ios/App/App.xcworkspace App
    fi
    ;;
  nativescript-android)
    npm ci
    npm ci --prefix tools/android
    mkdir -p "$HOME/.gradle/init.d"
    cp tools/android/ci-maven-central.init.gradle "$HOME/.gradle/init.d/trackit-maven-central.gradle"
    if [ -n "$STORE" ]; then
      make_key
      set_version_code App_Resources/Android/app.gradle
      twice node tools/android/node_modules/nativescript/bin/tns build android --release --aab --no-hmr \
        --key-store-path "$KEYSTORE" --key-store-password android --key-store-alias test \
        --key-store-alias-password android --copy-to "$OUT/app.aab"
    else
      twice npm run build:android:debug
      keep_apk platforms/android/TrackIt-debug.apk
    fi
    ;;
  nativescript-ios)
    # NativeScript names the iPhone app after the folder, and the name "app" collides with its own bundle folder.
    copy=$(mktemp -d)/trackit
    cp -R . "$copy"
    cd "$copy"
    npm ci
    npm ci --prefix tools/android
    if [ ! -d App_Resources/iOS ]; then
      template=$(mktemp -d)
      npm pack --pack-destination "$template" "@nativescript/template-blank-ts@8.8" > /dev/null
      tar -xzf "$template"/*.tgz -C "$template"
      cp -R "$template/package/App_Resources/iOS" App_Resources/iOS
    fi
    ios_icon App_Resources/iOS/Assets.xcassets/AppIcon.appiconset
    if [ -n "$STORE" ]; then
      twice node tools/android/node_modules/nativescript/bin/tns prepare ios --release --no-hmr
      workspace=$(find platforms/ios -maxdepth 1 -name '*.xcworkspace' | head -1)
      xcode_app "${workspace:-platforms/ios/trackit.xcodeproj/project.xcworkspace}" trackit
    else
      twice node tools/android/node_modules/nativescript/bin/tns build ios --no-hmr
      keep_app "$(find platforms/ios/build -maxdepth 2 -name '*.app' | head -1)"
    fi
    ;;
  maui-android)
    dotnet workload install maui-android
    if [ -n "$STORE" ]; then
      dotnet publish TimeTracker.csproj -f net11.0-android -c Release -p:AndroidPackageFormat=aab \
        -p:ApplicationVersion="$BUILD"
      keep_aab "$(find bin -name '*-Signed.aab' | head -1)"
    else
      dotnet publish TimeTracker.csproj -f net11.0-android -c Release -p:AndroidPackageFormat=apk
      keep_apk "$(find bin -name '*-Signed.apk' | head -1)"
    fi
    ;;
  maui-ios)
    if [ -n "$STORE" ]; then
      dotnet workload install maui-ios maui-android
      dotnet build TimeTracker.csproj -f net11.0-ios -c Release -r ios-arm64 -p:EnableCodeSigning=false \
        -p:ApplicationVersion="$BUILD"
      keep_app "$(find bin -name '*.app' -path '*ios-arm64*' | head -1)"
    else
      dotnet workload install maui-ios
      dotnet build TimeTracker.csproj --configuration Debug -p:MauiIosSimulatorCheck=true
      keep_app "$(find bin -name '*.app' -path '*iossimulator-arm64*' | head -1)"
    fi
    ;;
  compose-android)
    if [ -n "$STORE" ]; then
      set_version_code app/build.gradle.kts
      twice ./gradlew :app:bundleRelease --console=plain
      keep_aab app/build/outputs/bundle/release/app-release.aab
    else
      twice ./gradlew :app:assembleDebug --console=plain
      keep_apk app/build/outputs/apk/debug/app-debug.apk
    fi
    ;;
  swiftui-ios)
    # A Swift package has no app bundle: wrap the same sources in a throwaway Xcode project. The target is not
    # called $NAME, because the package already brings a scheme with that name.
    command -v xcodegen > /dev/null || brew install --quiet xcodegen
    mkdir -p Assets.xcassets
    echo '{"info":{"author":"xcode","version":1}}' > Assets.xcassets/Contents.json
    ios_icon Assets.xcassets/AppIcon.appiconset
    cat > project.yml << YML
name: $NAME
options:
  deploymentTarget: {iOS: "17.0"}
packages:
  Core: {path: .}
targets:
  ${NAME}App:
    type: application
    platform: iOS
    sources: [Sources/$NAME, Assets.xcassets]
    dependencies:
      - {package: Core, product: ${NAME}Core}
    settings:
      PRODUCT_NAME: $NAME
      PRODUCT_BUNDLE_IDENTIFIER: $PACKAGE
      GENERATE_INFOPLIST_FILE: YES
      MARKETING_VERSION: "1.0"
      CURRENT_PROJECT_VERSION: "$BUILD"
      ${ICON:+ASSETCATALOG_COMPILER_APPICON_NAME: AppIcon}
      INFOPLIST_KEY_UISupportedInterfaceOrientations: UIInterfaceOrientationPortrait
      TARGETED_DEVICE_FAMILY: "1"
      INFOPLIST_KEY_UILaunchScreen_Generation: YES
      SWIFT_VERSION: "5.0"
YML
    xcodegen generate
    xcode_app "$NAME.xcodeproj/project.xcworkspace" "${NAME}App"
    ;;
  *)
    echo "no way to build $KIND for $PLATFORM" >&2
    exit 2
    ;;
esac

if [ -n "$STORE" ] && [ "$PLATFORM" = android ]; then
  rm -f "$KEYSTORE"
  test -s "$OUT/app.aab"
  exit 0
fi
if [ -n "$STORE" ]; then
  rm -f "$OUT/App.entitlements"
  rights=$(find . -name '*.entitlements' -not -path '*/Pods/*' -not -path '*/node_modules/*' -not -path '*/build*' -not -path '*/macos/*' \
    -not -name '*Debug*')
  # The sandbox is a right of Mac apps: such a file belongs to the framework's Mac half.
  rights=$(while IFS= read -r file; do
    [ -z "$file" ] || grep -q com.apple.security.app-sandbox "$file" || echo "$file"
  done <<< "$rights")
  if [ "$(grep -c . <<< "$rights")" -gt 1 ]; then
    printf 'more than one entitlements file, choose the one of the app in build.sh:\n%s\n' "$rights" >&2
    exit 1
  fi
  [ -z "$rights" ] || cp "$rights" "$OUT/App.entitlements"
  /usr/libexec/PlistBuddy -c "Set :CFBundleVersion $BUILD" "$OUT/App.app/Info.plist" ||
    /usr/libexec/PlistBuddy -c "Add :CFBundleVersion string $BUILD" "$OUT/App.app/Info.plist"
  # A generated iPhone project makes up its own name; apps.json has the one that is registered at Apple.
  [ -z "${IOS_ID:-}" ] || /usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier $IOS_ID" "$OUT/App.app/Info.plist"
  # Apple refuses the name of one of its own apps.
  if [ -n "${IOS_TITLE:-}" ]; then
    /usr/libexec/PlistBuddy -c "Set :CFBundleName $IOS_TITLE" "$OUT/App.app/Info.plist"
    /usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName $IOS_TITLE" "$OUT/App.app/Info.plist" ||
      /usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string $IOS_TITLE" "$OUT/App.app/Info.plist"
  fi
fi
if [ "$PLATFORM" = android ]; then
  tools=$(find "$ANDROID_HOME/build-tools" -mindepth 1 -maxdepth 1 -type d | sort -V | tail -1)
  make_key
  # A smaller copy for a real phone: the emulator's half taken out, then aligned and signed again.
  cp "$OUT/app.apk" "$OUT/work.apk"
  zip -q -d "$OUT/work.apk" 'lib/x86/*' 'lib/x86_64/*' || [ $? -eq 12 ]
  "$tools/zipalign" -f -P 16 4 "$OUT/work.apk" "$OUT/app-phone.apk"
  # Both files get the same key, so one can replace the other on a phone.
  for apk in app.apk app-phone.apk; do
    "$tools/apksigner" sign --ks "$KEYSTORE" --ks-pass pass:android "$OUT/$apk"
    "$tools/apksigner" verify "$OUT/$apk"
  done
  rm -f "$OUT/work.apk" "$OUT"/*.idsig "$KEYSTORE"
  "$tools/aapt2" dump badging "$OUT/app.apk" | sed -n "s/^package: name='\([^']*\)'.*/\1/p" > "$OUT/app-id.txt"
else
  /usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$OUT/App.app/Info.plist" > "$OUT/app-id.txt"
fi
test -s "$OUT/app-id.txt"
