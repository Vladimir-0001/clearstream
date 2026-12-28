import { isOrigin, Origin, Server } from "./servers";
export type { Origin } from "./servers";
export { isOrigin } from "./servers";

// The shell talks to exactly one server at a time (src/servers.ts). When it doesn't answer, say so in its name and
// offer the other saved server, if there is one, instead of a blank page.
export function unreachable(
  server: Server,
  other: Server | null,
): { title: string; text: string; action: string; switchTo: Server | null } {
  return {
    title: `Can’t reach ${server.name}`,
    text: "Check that Tailscale is connected (if you use it) and the server is on. This opens by itself once it’s back.",
    action: "Try again",
    switchTo: other,
  };
}
export const ROUTES = [
  "home",
  "movies",
  "series",
  "library",
  "watchlist",
  "downloads",
  "connections",
  "accounts",
  "system",
  "search",
  "link",
] as const;
export type Route = (typeof ROUTES)[number];
export const isRoute = (value: unknown): value is Route =>
  typeof value === "string" && (ROUTES as readonly string[]).includes(value);
// Every check takes the chosen origin, so the other server is never trusted at the same time.
export function trustedPage(value: string, origin: Origin): boolean {
  try {
    const u = new URL(value);
    return (
      u.origin === origin && u.pathname === "/" && !u.username && !u.password
    );
  } catch {
    return false;
  }
}
export function navigationPolicy(
  value: string,
  origin: Origin,
): "internal" | "external" | "block" {
  try {
    const u = new URL(value);
    if (u.username || u.password) return "block";
    if (u.origin === origin) return "internal";
    return u.protocol === "https:" ? "external" : "block";
  } catch {
    return "block";
  }
}
// Day 28: the site's trailer player, a frame inside the page (the site's CSP frames only this host). Every other
// frame from another origin stays blocked.
export function trailerFrame(value: string): boolean {
  try {
    const u = new URL(value);
    return (
      u.origin === "https://www.youtube-nocookie.com" &&
      u.pathname.startsWith("/embed/") &&
      !u.username &&
      !u.password
    );
  } catch {
    return false;
  }
}
export type PageState = {
  type: "state";
  route: Route;
  canBack: boolean;
  modal: boolean;
  // The account menu (a popover) is open: it covers the web's own dock, so it covers the native one too.
  menu: boolean;
  // The site's sign-in or first-run form is on show (not merely "no session yet" while the check runs).
  signIn: boolean;
  // The page loaded but the session check is waiting or offline.
  reachNote?: boolean;
  // The full-screen player is open: the shell hides its own chrome.
  player: boolean;
  // The player shows a film (not an audio track): lock the phone to landscape.
  landscape: boolean;
  authenticated: boolean;
  // Current in-origin hash fragment (e.g. "#/movies?q=dune") for crash/Jetsam URL restoration.
  hash?: string;
};
export function parseState(
  data: string,
  url: string,
  origin: Origin,
): PageState | null {
  if (!trustedPage(url, origin) || data.length > 512) return null;
  try {
    const x = JSON.parse(data);
    if (
      x?.type !== "state" ||
      !isRoute(x.route) ||
      typeof x.canBack !== "boolean" ||
      typeof x.modal !== "boolean" ||
      typeof x.authenticated !== "boolean" ||
      (x.menu !== undefined && typeof x.menu !== "boolean") ||
      (x.signIn !== undefined && typeof x.signIn !== "boolean") ||
      (x.reachNote !== undefined && typeof x.reachNote !== "boolean") ||
      (x.player !== undefined && typeof x.player !== "boolean") ||
      (x.landscape !== undefined && typeof x.landscape !== "boolean") ||
      (x.hash !== undefined &&
        (typeof x.hash !== "string" ||
          x.hash.length > 256 ||
          (x.hash !== "" && !x.hash.startsWith("#")) ||
          /[\r\n\0]/.test(x.hash)))
    )
      return null;
    const state: PageState = {
      type: "state",
      route: x.route,
      canBack: x.canBack,
      modal: x.modal,
      menu: x.menu === true,
      signIn: x.signIn === true,
      reachNote: x.reachNote === true,
      player: x.player === true,
      landscape: x.player === true && x.landscape === true,
      authenticated: x.authenticated,
    };
    if (typeof x.hash === "string") state.hash = x.hash;
    return state;
  } catch {
    return null;
  }
}
// The account menu's "Servers" item asks the shell for its servers sheet. Nothing else crosses with it.
export function parseServersAsk(
  data: string,
  url: string,
  origin: Origin,
): boolean {
  if (!trustedPage(url, origin) || data.length > 64) return false;
  try {
    return JSON.parse(data)?.type === "servers";
  } catch {
    return false;
  }
}
// Heartbeat pong from the bridge's blank-WebView watchdog on foreground resume.
export const isPingId = (value: unknown): value is string =>
  typeof value === "string" && /^[a-zA-Z0-9_-]{1,64}$/.test(value);
export function parsePong(
  data: string,
  url: string,
  origin: Origin,
): string | null {
  if (!trustedPage(url, origin) || data.length > 128) return null;
  try {
    const x = JSON.parse(data);
    if (x?.type !== "pong" || !isPingId(x.id)) return null;
    return x.id;
  } catch {
    return null;
  }
}
// Only an enum chosen by native controls is ever interpolated into executable JS.
export function routeScript(route: Route, origin: Origin): string {
  if (!isRoute(route)) throw new Error("Unknown section");
  if (!isOrigin(origin)) throw new Error("Unknown server");
  return `if(location.origin===${JSON.stringify(origin)} && location.pathname==='/'){window.__clearView?.navigate(${JSON.stringify(route)});}true;`;
}
export function backScript(origin: Origin): string {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  return `if(location.origin===${JSON.stringify(origin)} && location.pathname==='/'){window.__clearView?.back();}true;`;
}
export function resumeScript(origin: Origin): string {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  return `if(location.origin===${JSON.stringify(origin)} && location.pathname==='/'){window.__clearView?.onResume?.();}true;`;
}
export function suspendScript(origin: Origin): string {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  return `if(location.origin===${JSON.stringify(origin)} && location.pathname==='/'){window.__clearView?.onSuspend?.();}true;`;
}
export function pingScript(origin: Origin, id: string): string {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  if (!isPingId(id)) throw new Error("Invalid ping id");
  return `if(location.origin===${JSON.stringify(origin)} && location.pathname==='/'){window.__clearView?.ping?.(${JSON.stringify(id)});}true;`;
}
// Recovery must remain available if a failed WebView last reported an open modal.
export const canReload = (modal: boolean, failed: boolean): boolean =>
  failed || !modal;

// Crash-loop guard for WKWebView Jetsam / renderer crashes and blank-WebView watchdog recoveries:
// allow at most 3 silent auto-recoveries within 30 s, then fall back cleanly to the error screen.
export const RECOVERY_MAX_ATTEMPTS = 3;
export const RECOVERY_WINDOW_MS = 30_000;
export const PING_WATCHDOG_MS = 2_000;

export function recordRecoveryAttempt(
  attempts: readonly number[],
  now: number,
  maxAttempts = RECOVERY_MAX_ATTEMPTS,
  windowMs = RECOVERY_WINDOW_MS,
): { allow: boolean; next: number[] } {
  const recent = attempts.filter(
    (t) => Number.isFinite(t) && t <= now && now - t < windowMs,
  );
  if (recent.length >= maxAttempts) return { allow: false, next: recent };
  return { allow: true, next: [...recent, now] };
}

// Validate a candidate URL for WebView crash/retry recovery; only trusted in-origin root URLs are restored.
export function recoveryUrl(
  candidate: string | null | undefined,
  origin: Origin,
): string {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  const fallback = origin + "/#/home";
  if (typeof candidate !== "string" || !candidate) return fallback;
  if (!trustedPage(candidate, origin)) return fallback;
  try {
    const u = new URL(candidate);
    if (!u.hash || u.hash === "#" || u.hash === "#/") {
      return fallback;
    }
    return trustedHashUrl(u.hash, origin) ?? fallback;
  } catch {
    return fallback;
  }
}

export function trustedHashUrl(
  hash: string | null | undefined,
  origin: Origin,
): string | null {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  if (
    typeof hash !== "string" ||
    !hash.startsWith("#/") ||
    hash.length > 256 ||
    /[\r\n\0]/.test(hash) ||
    /^#\/setup(?:[?#/]|$)/i.test(hash) ||
    /(?:[?&])token=/i.test(hash)
  )
    return null;
  const candidate = origin + "/" + hash;
  return trustedPage(candidate, origin) ? candidate : null;
}

// Compute the next cached recovery URL from a bridge state message.
// Privacy/security guard: clears back to Home whenever signed out, on sign-in/setup, or when the page clears
// location.hash (signOut/switchAccount/addAccount/showAuth), so one account's private URL or a setup token
// can never leak into another account or survive crash recovery.
export function nextLastTrustedUrl(
  prevUrl: string,
  state: Pick<PageState, "authenticated" | "signIn" | "hash">,
  origin: Origin,
): string {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  const home = origin + "/#/home";
  if (state.signIn || !state.authenticated) return home;
  if (state.hash === "" || state.hash === "#" || state.hash === "#/")
    return home;
  if (typeof state.hash === "string") {
    return trustedHashUrl(state.hash, origin) ?? home;
  }
  return recoveryUrl(prevUrl, origin);
}

// Compute the next cached recovery URL from onNavigationStateChange.
// Only records hashes while authenticated (not on sign-in/setup); never caches untrusted or sensitive URLs.
export function nextLastTrustedUrlFromNav(
  prevUrl: string,
  navUrl: string,
  auth: { authenticated: boolean; signIn: boolean },
  origin: Origin,
): string {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  const home = origin + "/#/home";
  if (auth.signIn) return home;
  if (!auth.authenticated) return recoveryUrl(prevUrl, origin);
  if (!trustedPage(navUrl, origin)) return recoveryUrl(prevUrl, origin);
  try {
    const u = new URL(navUrl);
    if (!u.hash || u.hash === "#" || u.hash === "#/") {
      return recoveryUrl(prevUrl, origin);
    }
    return trustedHashUrl(u.hash, origin) ?? home;
  } catch {
    return recoveryUrl(prevUrl, origin);
  }
}

// Only arm the blank-WebView ping watchdog when the WebView is on the root app document (where bridge.ts runs)
// or blank (silently terminated WKWebView); non-root same-origin pages intentionally skip bridge injection.
export function canWatchdogPing(
  currentUrl: string | null | undefined,
  origin: Origin,
): boolean {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  return (
    !currentUrl ||
    currentUrl === "about:blank" ||
    trustedPage(currentUrl, origin)
  );
}

export type ShellAppState =
  "active" | "inactive" | "background" | "unknown" | "extension";

export function normalizeAppState(value: unknown): ShellAppState {
  if (
    value === "active" ||
    value === "inactive" ||
    value === "background" ||
    value === "unknown" ||
    value === "extension"
  )
    return value;
  return "active";
}

export type AppStateDecision =
  | { action: "none"; resetErrorRetry: boolean }
  | { action: "suspend"; resetErrorRetry: boolean }
  | {
      action: "resume";
      recoverPending: boolean;
      retryError: boolean;
      notifyWeb: boolean;
      startWatchdog: boolean;
    };

// Pure AppState transition table used by Shell so foreground/background lifecycle branches stay unit-testable.
export function decideAppStateChange(
  prev: ShellAppState,
  next: ShellAppState,
  state: {
    pendingRecover: boolean;
    error: boolean;
    errorAutoRetried: boolean;
    loading: boolean;
    wasBackgrounded: boolean;
  },
): AppStateDecision {
  if (prev === "active" && (next === "inactive" || next === "background")) {
    return { action: "suspend", resetErrorRetry: next === "background" };
  }
  if (prev !== "active" && next === "background") {
    return { action: "none", resetErrorRetry: true };
  }
  if (prev !== "active" && next === "active") {
    if (state.pendingRecover) {
      return {
        action: "resume",
        recoverPending: true,
        retryError: false,
        notifyWeb: false,
        startWatchdog: false,
      };
    }
    if (state.error && !state.errorAutoRetried) {
      return {
        action: "resume",
        recoverPending: false,
        retryError: true,
        notifyWeb: false,
        startWatchdog: false,
      };
    }
    const live = !state.loading && !state.error;
    const fromBackground = state.wasBackgrounded || prev === "background";
    return {
      action: "resume",
      recoverPending: false,
      retryError: false,
      notifyWeb: live,
      startWatchdog: live && fromBackground,
    };
  }
  return { action: "none", resetErrorRetry: false };
}
