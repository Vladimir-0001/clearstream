# Clearstream for Android

One app for phones, tablets, Android TV, Google TV and Fire TV. It’s written in Kotlin and plays with Media3.

## Build

You need JDK 17 or newer and the Android SDK with `platforms;android-35` and `build-tools;36.0.0`. From the folder you cloned:

```sh
cd apps/android
echo "sdk.dir=$HOME/Android/Sdk" > local.properties
./gradlew testDebugUnitTest assembleDebug
```

The app is `app/build/outputs/apk/debug/app-debug.apk`.

## Install on a real device (free)

You don’t need a developer account.

**Phone or tablet**

1. Copy the APK to the device and open it.
2. Allow installs from that app when Android asks.
3. Open Clearstream, type your server’s address and sign in.

**Android TV or Google TV**

1. In **Settings → System → About**, press **Android TV OS build** seven times.
2. In **Developer options**, turn on USB or network debugging.
3. On your computer, with the TV’s address:

```sh
adb connect TV_ADDRESS:5555
adb install app/build/outputs/apk/debug/app-debug.apk
```

**Fire TV**

1. In **Settings → My Fire TV → About**, press the device’s name seven times.
2. In **Developer options**, turn on **ADB debugging**.
3. Use the same two `adb` commands.

On a TV, the sign-in screen shows an address to open on a phone on the same Wi-Fi.

## Sign your own release

A release build needs your own key. Keep it safe: Android accepts an update only if it’s signed with the same key.

```sh
keytool -genkeypair -keystore ~/clearstream.jks -alias clearstream -keyalg RSA -keysize 4096 -validity 10000
```

Create `~/.config/clearstream-apps/android/keystore.properties` with `storeFile`, `storePassword`, `keyAlias` and
`keyPassword`. To keep that file somewhere else, set `CLEARSTREAM_SIGNING` to its path. Then run
`./gradlew assembleRelease`. Keep the key and that file outside the repository.

The debug app installs beside the release app, so you can keep both.
