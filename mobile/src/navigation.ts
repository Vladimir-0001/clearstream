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
    text: "Check that Tailscale is connected (if you use it) and the server is on, then try again.",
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
      (x.menu !== undefined && typeof x.menu !== "boolean") ||
      (x.signIn !== undefined && typeof x.signIn !== "boolean") ||
      (x.player !== undefined && typeof x.player !== "boolean") ||
      (x.landscape !== undefined && typeof x.landscape !== "boolean")
    )
      return null;
    return {
      type: "state",
      route: x.route,
      canBack: x.canBack,
      modal: x.modal,
      menu: x.menu === true,
      signIn: x.signIn === true,
      player: x.player === true,
      landscape: x.player === true && x.landscape === true,
      authenticated: x.authenticated,
    };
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
// Recovery must remain available if a failed WebView last reported an open modal.
export const canReload = (modal: boolean, failed: boolean): boolean =>
  failed || !modal;
