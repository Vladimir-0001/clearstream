// The installed iPhone app (TestFlight): its config, audio session and EAS setup (README "TestFlight").
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { AUDIO_MODE, splashDone } from "../src/media";

const read = (path: string) =>
  readFileSync(new URL("../" + path, import.meta.url), "utf8");
const app = JSON.parse(read("app.json")).expo;
const eas = JSON.parse(read("eas.json"));

test("Picture in Picture and sound out of sight: background audio; the only asks are the camera (Scan QR) and the home network", () => {
  assert.equal(app.ios.bundleIdentifier, "net.clearstream.app");
  assert.deepEqual(app.ios.infoPlist.UIBackgroundModes, ["audio"]);
  assert.equal(app.ios.infoPlist.ITSAppUsesNonExemptEncryption, false);
  // Day 31: a LAN server (http://host:port) is reached under App Transport Security's local exception, after iOS's
  // local-network ask; the camera ask comes from expo-camera's plugin, only when Scan QR is pressed.
  assert.deepEqual(
    Object.keys(app.ios.infoPlist).filter((k) => /UsageDescription$/.test(k)),
    ["NSLocalNetworkUsageDescription"],
  );
  assert.deepEqual(app.ios.infoPlist.NSAppTransportSecurity, {
    NSAllowsLocalNetworking: true,
  });
  const plugin = (name: string) =>
    app.plugins.find((p: unknown) => Array.isArray(p) && p[0] === name)?.[1];
  // expo-audio and expo-camera would otherwise each add a microphone prompt the app never uses.
  assert.equal(plugin("expo-audio").microphonePermission, false);
  assert.equal(plugin("expo-audio").enableBackgroundPlayback, true);
  assert.equal(plugin("expo-camera").microphonePermission, false);
  assert.match(plugin("expo-camera").cameraPermission, /only to scan the code/);
});

test("the audio session plays with the ring switch on silent and out of sight, and never records", () => {
  assert.equal(AUDIO_MODE.playsInSilentMode, true);
  assert.equal(AUDIO_MODE.shouldPlayInBackground, true);
  assert.equal(AUDIO_MODE.interruptionMode, "doNotMix");
  assert.equal(AUDIO_MODE.allowsRecording, false);
});

test("guard: the WebView keeps inline playback, PiP and AirPlay on, and starts films without a second tap", () => {
  const shell = read("App.tsx");
  for (const prop of [
    "allowsInlineMediaPlayback",
    "allowsPictureInPictureMediaPlayback",
    "allowsAirPlayForMediaPlayback",
    "mediaPlaybackRequiresUserAction={false}",
  ])
    assert.ok(shell.includes(prop), prop);
  assert.match(shell, /setAudioModeAsync\(AUDIO_MODE\)/);
});

test("the splash waits for the first page, and never outlasts a failure", () => {
  assert.equal(splashDone(true, false), false);
  assert.equal(splashDone(false, false), true);
  assert.equal(splashDone(true, true), true);
});

test("the icon is 1024 px square with no alpha channel (App Store Connect refuses one)", () => {
  const png = readFileSync(new URL("../" + app.icon, import.meta.url));
  assert.equal(png.readUInt32BE(16), 1024);
  assert.equal(png.readUInt32BE(20), 1024);
  assert.equal(png[25], 2); // IHDR colour type 2: RGB, no alpha
});

test("EAS: a store build on the production channel, and OTA updates for the same app version", () => {
  const prod = eas.build.production;
  assert.equal(prod.distribution, "store");
  assert.equal(prod.channel, "production");
  assert.equal(eas.cli.appVersionSource, "remote");
  assert.equal(prod.autoIncrement, true);
  assert.deepEqual(app.runtimeVersion, { policy: "appVersion" });
  assert.equal(
    app.updates.url,
    "https://u.expo.dev/" + app.extra.eas.projectId,
  );
});

test("EAS commands upload only this folder, never the rest of the repository", () => {
  const wrapper = read("scripts/eas.sh");
  assert.match(wrapper, /export EAS_NO_VCS=1 EAS_PROJECT_ROOT="\$here"/);
  const scripts = JSON.parse(read("package.json")).scripts;
  for (const name of ["ios:build", "ios:submit", "ios:update"])
    assert.match(scripts[name], /^sh scripts\/eas\.sh /, name);
  // EAS archives the folder minus .gitignore: signing files stay out of both.
  const ignored = read(".gitignore").split("\n");
  for (const pattern of ["*.p8", "*.p12", "*.mobileprovision"])
    assert.ok(ignored.includes(pattern), pattern);
});

test("the submit profile names the API key only through environment variables", () => {
  assert.deepEqual(eas.submit.production.ios, {
    ascAppId: "0000000000", // App Store Connect's numeric app ID: an ID, not a secret
    ascApiKeyPath: "$EXPO_ASC_API_KEY_PATH",
    ascApiKeyIssuerId: "$EXPO_ASC_ISSUER_ID",
    ascApiKeyId: "$EXPO_ASC_KEY_ID",
  });
});
