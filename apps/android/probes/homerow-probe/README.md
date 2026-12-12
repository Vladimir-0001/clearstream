# Home-row probe (throwaway, day 34)

A 12 KB debug APK that asks one question of an Android TV or Google TV set: **does the launcher show a sideloaded
app's Watch Next entry and preview channel?** Result on the family's Google TV (2026-12-07): no, see
[docs/TV-HOME-SCREENS.md section 5a](../../../../docs/TV-HOME-SCREENS.md). Not part of the app build (the app's
`settings.gradle.kts` includes only `:app`).

- Package `com.clearstream.probe.homerow`, never the real app's id. No dependencies, plain `android.media.tv.TvContract`.
- Writes only public-domain films with public Wikimedia posters. No account, no household data.

```sh
cd apps/android/probes/homerow-probe
ANDROID_HOME=~/Android/Sdk GRADLE_USER_HOME=~/.cache/clearstream-apps/android/gradle-home \
  ../../gradlew -p . --offline assembleDebug && ../../gradlew -p . --stop
ADB="adb -s <tv-ip>:5555"
$ADB shell setprop log.tag.CsProbe V          # the Hisense logs only errors otherwise
$ADB install app/build/outputs/apk/debug/app-debug.apk
$ADB shell am start -n com.clearstream.probe.homerow/.ProbeActivity --es mode write      # write + ask for approval
$ADB shell am start -n com.clearstream.probe.homerow/.ProbeActivity --es mode list       # read back (logcat CsProbe)
# look at the home screen; a press on a tile logs OPENED_FROM_ROW uri=csprobe://open/...
$ADB shell am start -n com.clearstream.probe.homerow/.ProbeActivity --es mode clean      # remove every row it wrote
$ADB uninstall com.clearstream.probe.homerow
$ADB shell setprop log.tag.CsProbe "''"
```

Always run `clean` before `uninstall`: Watch Next is device-wide and the household would see a leftover entry on a
launcher that does show it.
