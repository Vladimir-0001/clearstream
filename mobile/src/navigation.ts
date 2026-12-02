// The shell talks to exactly one of these at a time (README "Main by default; Beta for checks we ask for").
export const SERVERS = {
  main: "https://nas.example.ts.net:8451",
  beta: "https://nas.example.ts.net:21339",
} as const;
export type Server = keyof typeof SERVERS;
// Main keeps the owner's progress and the hand-off between screens; beta's database is replaced nightly.
export const DEFAULT_SERVER: Server = "main";
export const SERVER_LABEL: Record<Server, string> = {
  beta: "Beta",
  main: "Main",
};
// Only beta is labelled in the shell's chrome; the everyday server needs no word.
export const serverBadge = (server: Server): string | null =>
  server === "beta" ? SERVER_LABEL.beta : null;
export const isServer = (value: unknown): value is Server =>
  value === "beta" || value === "main";
export const otherServer = (server: Server): Server =>
  server === "beta" ? "main" : "beta";
// The shell's own storage for the choice; App.tsx backs it with a file in the app's documents.
export type ChoiceStore = { read(): string | null; write(value: string): void };
export function loadServer(store: ChoiceStore): Server {
  try {
    const saved = store.read()?.trim();
    return isServer(saved) ? saved : DEFAULT_SERVER;
  } catch {
    return DEFAULT_SERVER;
  }
}
export function saveServer(store: ChoiceStore, server: Server): void {
  try {
    store.write(server);
  } catch {
    // The switch still applies now; only the next launch falls back to main.
  }
}
// Beta is for checks the team asks for: when it fails, offer the one way back instead of a blank page.
export function unreachable(server: Server): {
  title: string;
  text: string | null;
  action: string;
  switchTo: Server | null;
} {
  return server === "beta"
    ? {
        title: "Beta isn’t answering.",
        text: null,
        action: "Open Main",
        switchTo: "main",
      }
    : {
        title: "Can’t reach Clearstream",
        text: "Check that Tailscale is connected and your NAS is online, then try again.",
        action: "Try again",
        switchTo: null,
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
] as const;
export type Route = (typeof ROUTES)[number];
export const isRoute = (value: unknown): value is Route =>
  typeof value === "string" && (ROUTES as readonly string[]).includes(value);
export type Origin = (typeof SERVERS)[Server];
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
  // The full-screen player is open: the shell hides its own chrome.
  player: boolean;
  // The player shows a film (not an audio track): lock the phone to landscape.
  landscape: boolean;
  authenticated: boolean;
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
      (x.player !== undefined && typeof x.player !== "boolean") ||
      (x.landscape !== undefined && typeof x.landscape !== "boolean")
    )
      return null;
    return {
      type: "state",
      route: x.route,
      canBack: x.canBack,
      modal: x.modal,
      player: x.player === true,
      landscape: x.player === true && x.landscape === true,
      authenticated: x.authenticated,
    };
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
export const isOrigin = (value: unknown): value is Origin =>
  value === SERVERS.beta || value === SERVERS.main;

// Recovery must remain available if a failed WebView last reported an open modal.
export const canReload = (modal: boolean, failed: boolean): boolean =>
  failed || !modal;
