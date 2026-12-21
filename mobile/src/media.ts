// The installed iPhone app (TestFlight) plays the website's films in its WebView. iOS ties Picture in Picture and
// sound with the app out of sight to the app's audio session: category `playback` (set by playsInSilentMode, which
// also keeps sound with the ring switch on silent) and `UIBackgroundModes: audio` (app.json, via the expo-audio
// plugin). doNotMix pauses other apps' music while a film plays, as streaming apps do. The mode only names the
// category; WebKit activates the session when a film starts, so opening the app never stops someone's music.
export const AUDIO_MODE = {
  playsInSilentMode: true,
  shouldPlayInBackground: true,
  interruptionMode: "doNotMix",
  allowsRecording: false,
} as const;

// The slow-load screen keeps the request alive and offers Servers.
export const splashDone = (loading: boolean, error: boolean, slow = false) =>
  !loading || error || slow;
