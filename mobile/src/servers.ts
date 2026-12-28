// Which Clearstream servers the app knows (README "Connect the app to your server"). No address is written into the
// code: a build either brings presets (EXPO_PUBLIC_DEFAULT_SERVERS, from a private file or EAS's environment, never
// Git) or opens on the Connect screen. Everything here is pure; App.tsx backs the store with a file.

// scheme://host[:port], as URL.origin writes it (lower-case host, no default port, no path).
export type Origin = string;
export type Server = { name: string; origin: Origin };
export type ServerList = { servers: Server[]; current: Origin | null };
export type TextStore = { read(): string | null; write(value: string): void };

const LOCAL = /^(localhost|\d{1,3}(\.\d{1,3}){3}|[^.]+|.+\.local)$/i;

// What someone typed or scanned, as the origin to save, or null. No scheme: http for a LAN name (an IP address,
// localhost, a .local name or a bare host name), https otherwise. A path, query or #hash is dropped: a pasted
// "https://host:8451/#/home" is the server at https://host:8451. A user:password@ is refused, never stored.
export function normalizeAddress(input: string): Origin | null {
  const text = input.trim();
  if (!text || /\s/.test(text)) return null;
  const withScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(text)
    ? text
    : `${LOCAL.test(text.split(/[/:?#]/)[0]) ? "http" : "https"}://${text}`;
  try {
    const u = new URL(withScheme);
    if (u.protocol !== "https:" && u.protocol !== "http:") return null;
    if (u.username || u.password || !u.hostname) return null;
    return u.origin;
  } catch {
    return null;
  }
}
export const isOrigin = (value: unknown): value is Origin =>
  typeof value === "string" && normalizeAddress(value) === value;

// The name a server gets when it's added without one: its host, without "www.".
export const defaultName = (origin: Origin): string =>
  new URL(origin).hostname.replace(/^www\./, "");

function sanitize(entries: unknown): Server[] {
  const out: Server[] = [];
  if (!Array.isArray(entries)) return out;
  for (const e of entries) {
    const origin = normalizeAddress(String(e?.url ?? e?.origin ?? ""));
    if (!origin || out.some((s) => s.origin === origin)) continue;
    const name =
      typeof e?.name === "string" && e.name.trim()
        ? e.name.trim().slice(0, 40)
        : defaultName(origin);
    out.push({ name, origin });
  }
  return out;
}

// EXPO_PUBLIC_DEFAULT_SERVERS: a JSON array of {"name", "url"}, the first opening by default. Anything unreadable is
// no presets (the Connect screen), never a crash.
export function parsePresets(raw: string | undefined): Server[] {
  if (!raw) return [];
  try {
    return sanitize(JSON.parse(raw));
  } catch {
    return [];
  }
}

// Saved list first. With none (a first launch), the presets; until day 31 the app saved only "main" or "beta"
// (clearstream-server.txt), so a saved "beta" opens a preset named Beta, keeping where the owner left off.
export function loadServers(
  store: TextStore,
  presets: Server[],
  legacy: TextStore,
): ServerList {
  try {
    const saved = JSON.parse(store.read() ?? "null");
    // Only the explicit last-removal record should suppress presets on a fresh launch.
    if (
      Array.isArray(saved?.servers) &&
      !saved.servers.length &&
      saved.current === null
    )
      return { servers: [], current: null };
    const servers = sanitize(saved?.servers);
    if (servers.length) {
      const current = servers.some((s) => s.origin === saved.current)
        ? saved.current
        : servers[0].origin;
      return { servers, current };
    }
  } catch {
    // An unreadable list: start again from the presets.
  }
  let old: string | null = null;
  try {
    old = legacy.read()?.trim() ?? null;
  } catch {
    old = null;
  }
  const beta = presets.find((s) => s.name.toLowerCase() === "beta");
  const current =
    old === "beta" && beta ? beta.origin : (presets[0]?.origin ?? null);
  return { servers: presets, current };
}
export function saveServers(store: TextStore, list: ServerList): void {
  try {
    store.write(JSON.stringify(list));
  } catch {
    // The change applies now; only the next launch falls back.
  }
}
export function addServer(list: ServerList, server: Server): ServerList {
  const servers = list.servers.some((s) => s.origin === server.origin)
    ? list.servers
    : [...list.servers, server];
  return { servers, current: server.origin };
}
export function removeServer(list: ServerList, origin: Origin): ServerList {
  const servers = list.servers.filter((s) => s.origin !== origin);
  const current =
    list.current === origin ? (servers[0]?.origin ?? null) : list.current;
  return { servers, current };
}
export const currentServer = (list: ServerList): Server | null =>
  list.servers.find((s) => s.origin === list.current) ?? null;
// Only a server other than the first is named under the switcher: the everyday one needs no word.
export function serverBadge(list: ServerList): string | null {
  const i = list.servers.findIndex((s) => s.origin === list.current);
  return i > 0 ? list.servers[i].name : null;
}

// Is this a Clearstream? The server's no-sign-in hello (docs/IPHONE-APP.md); a server from before it (404) is judged
// by its page's <title>. A redirect (http to https) gives the address it ended at.
export type Check =
  | { ok: true; origin: Origin }
  | { ok: false; problem: "unreachable" | "busy" | "not-clearstream" };
export const PROBLEM_WORDS = {
  invalid:
    "That doesn’t look like an address. Try one like https://clearstream.example.com.",
  unreachable:
    "Nothing answered at that address. Check the spelling first, then that the server is on and your phone is online.",
  busy: "Can’t connect right now. Try again in a moment.",
  "not-clearstream": "That’s not a Static server.",
} as const;
type Fetch = (
  url: string,
  init: { signal: AbortSignal },
) => Promise<{
  ok: boolean;
  status: number;
  url: string;
  text(): Promise<string>;
}>;
export async function checkServer(
  origin: Origin,
  fetchFn: Fetch,
  timeoutMs = 8000,
  abort = new AbortController(),
): Promise<Check> {
  // One deadline for the hello and the optional legacy page check.
  const timer = setTimeout(() => abort.abort(), timeoutMs);
  const ask = async (path: string) => {
    const res = await fetchFn(origin + path, { signal: abort.signal });
    const body = res.ok ? await res.text() : "";
    if (abort.signal.aborted) throw new Error("Connection check cancelled");
    return { res, body };
  };
  const unavailable = (status: number) => status === 429 || status >= 500;
  const landed = (url: string) => normalizeAddress(url) ?? origin;
  try {
    const hello = await ask("/api/app/hello");
    if (unavailable(hello.res.status)) return { ok: false, problem: "busy" };
    if (hello.res.ok) {
      try {
        if (JSON.parse(hello.body)?.app === "clearstream")
          return { ok: true, origin: landed(hello.res.url) };
      } catch {
        // not JSON: not a Clearstream's hello
      }
      return { ok: false, problem: "not-clearstream" };
    }
    if (hello.res.status !== 404)
      return { ok: false, problem: "not-clearstream" };
    const page = await ask("/");
    if (unavailable(page.res.status)) return { ok: false, problem: "busy" };
    return page.res.ok && /<title>\s*(?:Static|Clearstream)\s*<\/title>/i.test(page.body)
      ? { ok: true, origin: landed(page.res.url) }
      : { ok: false, problem: "not-clearstream" };
  } catch {
    return { ok: false, problem: "unreachable" };
  } finally {
    clearTimeout(timer);
  }
}

// A scanned code: Settings' code holds the server's address only (docs/IPHONE-APP.md).
export const scannedAddress = (data: string): Origin | null =>
  normalizeAddress(data);
