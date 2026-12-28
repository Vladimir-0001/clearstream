// The App Store version (app.config.js, README "The App Store version"): it plays what's already in a server's library
// and nothing else. It names itself in every request (AGENT), and the server leaves out everything that gets films
// (app/playeronly.py). A server too old to know that name would show it all, so the app doesn't open one.
import { checkServer, Origin, PROBLEM_WORDS } from "./servers";

export const STORE = process.env.EXPO_PUBLIC_STATIC_VARIANT === "store";
export const AGENT = "StaticPlayer/1.0";

const https = (value: string | undefined) =>
  value && /^https:\/\/[^/\s]+/.test(value) ? value : null;
export const DEMO = https(process.env.EXPO_PUBLIC_STORE_DEMO);
export const GUIDE = https(process.env.EXPO_PUBLIC_STORE_GUIDE);
export const PRIVACY = https(process.env.EXPO_PUBLIC_STORE_PRIVACY);

export const PROBLEMS = {
  ...PROBLEM_WORDS,
  ...(STORE && {
    invalid:
      "That doesn’t look like an address. Try one like https://static.example.com.",
  }),
  "needs-update":
    "This server needs an update before this app can use it. Update Static on the server, then try again.",
};
// A saved server's address was right once, so its page (src/StoreGate.tsx) blames the network, not the spelling.
export const SAVED_PROBLEMS = {
  ...PROBLEMS,
  unreachable:
    "Your phone or the server may be offline. This opens by itself once it’s back.",
  busy: "The server is busy or starting up. This opens by itself once it’s ready.",
};
export type StoreCheck =
  | { ok: true; origin: Origin }
  | { ok: false; problem: Exclude<keyof typeof PROBLEMS, "invalid"> };

type Fetch = Parameters<typeof checkServer>[1];
export async function checkStoreServer(
  origin: Origin,
  fetchFn: Fetch,
  timeoutMs?: number,
  abort?: AbortController,
): Promise<StoreCheck> {
  let playerOnly = false;
  const named: Fetch = async (url, init) => {
    const res = await fetchFn(url, {
      ...init,
      headers: {
        ...(init as { headers?: Record<string, string> }).headers,
        "User-Agent": AGENT,
      },
    } as typeof init);
    return {
      ok: res.ok,
      status: res.status,
      url: res.url,
      text: async () => {
        const body = await res.text();
        if (url.endsWith("/api/app/hello"))
          try {
            playerOnly = JSON.parse(body)?.player_only === true;
          } catch {
            // not a hello: checkServer says so
          }
        return body;
      },
    };
  };
  const found = await checkServer(origin, named, timeoutMs, abort);
  if (found.ok && !playerOnly) return { ok: false, problem: "needs-update" };
  if (found.ok) passed = { origin: found.origin, at: Date.now() };
  return found;
}
// "Try the demo" and Connect ask the server, then its page opens: that answer is seconds old, so it isn't asked for twice.
let passed: { origin: Origin; at: number } | null = null;
export const justPassed = (origin: Origin) =>
  passed?.origin === origin && Math.abs(Date.now() - passed.at) < 10_000;

export const appCheck: typeof checkStoreServer = STORE
  ? checkStoreServer
  : checkServer;
