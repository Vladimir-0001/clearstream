// Two apps from one code base (README "The App Store version"). EXPO_PUBLIC_STATIC_VARIANT picks:
//   unset or "family"  the private app: app.json exactly as it stands, untouched.
//   "store"            the public App Store app: its own identity, no updates from anywhere, no built-in servers.
// The same value reaches the app's own code (src/store.ts), so a build can't be half one and half the other.
const VARIANT = "EXPO_PUBLIC_STATIC_VARIANT";
const ADDRESSES = [
  "EXPO_PUBLIC_STORE_DEMO",
  "EXPO_PUBLIC_STORE_GUIDE",
  "EXPO_PUBLIC_STORE_PRIVACY",
];
// Every EXPO_PUBLIC_ value can end up readable in the app, so the store app takes these and no others.
const KNOWN = new Set([
  VARIANT,
  ...ADDRESSES,
  "EXPO_PUBLIC_DEFAULT_SERVERS",
  "EXPO_PUBLIC_GLASS_TOPBAR",
  // Expo's bundler sets this one itself, to the app's own folder, and then reads this file again.
  "EXPO_PUBLIC_PROJECT_ROOT",
]);

// Registered at Apple on December 26, 2026. An app keeps its bundle ID forever.
const STORE_ID = "com.staticathome.player";
const STORE_PACKAGE = "com.staticathome.player";
// Its own EAS project, never the family's.
const STORE_PROJECT_ID = "e238a378-e5a3-427f-a4eb-385de1d3f7df";

function store(family, env) {
  const { updates, extra, ...shared } = family;
  const familyProject = extra?.eas?.projectId;
  if (STORE_PROJECT_ID === familyProject)
    throw new Error("The store app needs its own EAS project.");
  const presets = (env.EXPO_PUBLIC_DEFAULT_SERVERS ?? "").trim();
  if (presets && presets !== "[]")
    throw new Error(
      "The store app has no built-in servers: set EXPO_PUBLIC_DEFAULT_SERVERS to [].",
    );
  for (const name of Object.keys(env))
    if (name.startsWith("EXPO_PUBLIC_") && !KNOWN.has(name))
      throw new Error(`The store app doesn't take ${name}.`);
  for (const name of ADDRESSES) {
    const value = env[name];
    if (value ? !/^https:\/\/[^/\s]+/.test(value) : env.EAS_BUILD)
      throw new Error(`The store app needs an https address in ${name}.`);
  }
  return {
    ...shared,
    slug: "static-player",
    version: "1.0.1",
    // iPhone only for now: we have no iPad to prove it on, and Apple never lets an app take iPad support back. An iPad
    // still installs it and shows it in the size of a phone.
    ios: {
      ...shared.ios,
      bundleIdentifier: STORE_ID,
      supportsTablet: false,
    },
    android: { ...shared.android, package: STORE_PACKAGE },
    // Off, not only unset: the app never asks anyone for new code ("Data Not Collected").
    updates: { enabled: false },
    extra: { eas: { projectId: STORE_PROJECT_ID } },
  };
}

module.exports = ({ config }) => {
  const variant = process.env[VARIANT] || "family";
  // EAS names the profile it builds; the profile brings the update channel, so the two must agree.
  const profile = process.env.EAS_BUILD_PROFILE;
  if (profile && (profile === "store") !== (variant === "store"))
    throw new Error(`Profile "${profile}" can't build the ${variant} app.`);
  if (variant === "family") return config;
  if (variant === "store") return store(config, process.env);
  throw new Error(`${VARIANT} is "family" or "store", not "${variant}".`);
};
