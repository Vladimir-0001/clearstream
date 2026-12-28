import type { PageState, Route } from "./navigation";

// The floating dock of the site's mobile web UI (app/static/index.html `#tabbar`, styles.css `.tabbar`), as data. The
// app draws the same dock natively (src/TabBar.tsx) in iOS Liquid Glass; test/dock.test.ts reads the site's own
// markup and CSS and fails the day this list, an icon or a measurement drifts from it (docs/IPHONE-APP.md).
export type Prim =
  | { t: "path"; d: string }
  | {
      t: "rect";
      x: string;
      y: string;
      width: string;
      height: string;
      rx: string;
    };
export type Tab = { route: Route; title: string; icon: string; prims: Prim[] };
export const TABS: Tab[] = [
  {
    route: "home",
    title: "Home",
    icon: "i-home",
    prims: [
      {
        t: "path",
        d: "m3 10 9-7 9 7v10a2 2 0 0 1-2 2h-4v-7H9v7H5a2 2 0 0 1-2-2z",
      },
    ],
  },
  {
    route: "movies",
    title: "Movies",
    icon: "i-film",
    prims: [
      { t: "rect", x: "3", y: "3", width: "18", height: "18", rx: "2" },
      {
        t: "path",
        d: "M7 3v18M17 3v18M3 12h18M3 7.5h4M3 16.5h4M17 7.5h4M17 16.5h4",
      },
    ],
  },
  {
    route: "series",
    title: "TV Shows",
    icon: "i-tv",
    prims: [
      { t: "rect", x: "2", y: "7", width: "20", height: "14", rx: "2" },
      { t: "path", d: "m17 2-5 5-5-5" },
    ],
  },
  {
    route: "watchlist",
    title: "My List",
    icon: "i-bookmark",
    prims: [
      { t: "path", d: "m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z" },
    ],
  },
  {
    route: "library",
    title: "Library",
    icon: "i-library",
    prims: [
      { t: "path", d: "M22 12H2" },
      {
        t: "path",
        d: "M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z",
      },
      { t: "path", d: "M6 16h.01M10 16h.01" },
    ],
  },
];

// styles.css `.tabbar` at max-width 767px: inset 12px from the sides, 12px above the safe area; 60px high (--tabbar-h
// 72 minus the 12px float); 6px padding; radius 30; the pill is 12% white, radius 24, under the selected tab.
export const DOCK = {
  breakpoint: 768, // the site shows its header nav, not the dock, from here up
  side: 12,
  float: 12,
  height: 60,
  pad: 6,
  radius: 30,
  pillRadius: 24,
  labelSize: 11,
  iconSize: 22,
  strokeWidth: 1.75, // base.css `.icon`
  selectedStrokeWidth: 2.1, // styles.css `.tabbar a[aria-current] .icon`
  slide: 250, // the pill's glide, styles.css `.tabbar::before` (0.25s)
};

// The page's own width, which decides between the dock and the site's header nav. App.tsx's SafeAreaView pads the left
// and right safe areas (none while the player is full screen), so a landscape iPhone's page is narrower than its window:
// 844 pt less 47 + 47 leaves 750, where the site hides its header nav, so the dock must show (finding #24).
export function pageWidth(
  width: number,
  insets: { left: number; right: number },
  immersive: boolean,
): number {
  return immersive ? width : width - insets.left - insets.right;
}
// The dock's left and right offsets. It is absolutely placed in App.tsx's SafeAreaView, and an absolute view's offsets
// ignore its parent's padding (Yoga measures them from the border), so the side safe areas are added here: on an 844 pt
// landscape iPhone with 47 + 47 the page is x 47..797 and the dock 59..785, DOCK.side in from the page as in portrait.
export function dockSides(
  insets: { left: number; right: number },
  immersive: boolean,
): { left: number; right: number } {
  return immersive
    ? { left: DOCK.side, right: DOCK.side }
    : { left: DOCK.side + insets.left, right: DOCK.side + insets.right };
}
// The dock is the page's: it shows while a signed-in page is on show, and steps aside for whatever covers the web's own
// dock (a dialog, the account menu, the player), the keyboard, and the error screen.
export function dockVisible(
  page: Pick<PageState, "authenticated" | "modal" | "menu" | "player">,
  cover: { keyboard: boolean; immersive: boolean; error: boolean },
  width: number,
): boolean {
  return (
    page.authenticated &&
    !page.modal &&
    !page.menu &&
    !page.player &&
    !cover.keyboard &&
    !cover.immersive &&
    !cover.error &&
    width < DOCK.breakpoint
  );
}
// Signed out there is no account menu and no dock, so Servers (where a person who switched to a server they can't sign
// in to goes back) would be unreachable: a small native pill carries it until a page is signed in. The error screen has
// its own Servers button, and the keyboard and the player cover it as they cover the dock. Wait for the site's
// sign-in (or first-run) form or a connection notice, so a signed-in phone never sees it flash while the session check runs.
export const serversPillVisible = (
  page: Pick<PageState, "authenticated" | "signIn" | "reachNote">,
  cover: {
    keyboard: boolean;
    immersive: boolean;
    error: boolean;
    loading: boolean;
  },
): boolean =>
  !page.authenticated &&
  (page.signIn || page.reachNote === true) &&
  !cover.keyboard &&
  !cover.immersive &&
  !cover.error &&
  !cover.loading;
// The Servers pill's height (TabBar.tsx pillButton's minHeight; its label stops growing at 1.15x).
export const PILL_HEIGHT = 44;
// Finding #23: in landscape the site's centred sign-in card reached the pill's band and the pill sat on Sign in. While
// the pill shows, the web view ends above it (App.tsx keeps this room under the page), at every window shape, so the
// pill can't cover a web control however the site lays out. Player and signed-in pages hide it: no room.
export const pillRoom = (visible: boolean, bottomInset: number): number =>
  visible ? DOCK.float * 2 + PILL_HEIGHT + bottomInset : 0;
// Whether that room is kept. It follows the signed-out page, not the keyboard: when the keyboard took the room away,
// the page jumped 68-102 pt each time it opened or closed while someone typed (desk on #831). The keyboard covers the
// room anyway, and KeyboardAvoidingView pads only what the keyboard overlaps of the page (its frame's bottom minus the
// keyboard's top), so with the room kept the page still ends at the keyboard's top and the field stays in sight.
export const pillRoomKept = (
  page: Pick<PageState, "authenticated" | "signIn" | "reachNote">,
  cover: { immersive: boolean; error: boolean; loading: boolean },
): boolean => serversPillVisible(page, { ...cover, keyboard: false });
// The Servers entry's words. Only a server other than the first is named, so a second server (a beta) is never mistaken
// for the main one.
export const serversLabel = (badge: string | null): string =>
  badge ? `Servers · ${badge}` : "Servers";
// The site's `i-plug` icon (the account menu's Servers item uses the same one).
export const PLUG: Prim[] = [
  { t: "path", d: "M12 22v-5M9 8V2M15 8V2" },
  { t: "path", d: "M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8z" },
];
// The selected tab: its own route. Routes with no tab (Downloads, Sources, Accounts, Settings) select none and the
// pill fades, as the web's does.
export const selectedTab = (route: Route): number =>
  TABS.findIndex((tab) => tab.route === route);

export type Surface = {
  glass: boolean;
  fill: string | null;
  border: string;
  inactive: string;
  active: string;
};
// iOS 26 and up: the real Liquid Glass material. Anything else, and whenever the person asked for less transparency or
// more contrast: the web's own solid dock fill (`rgb(33 29 25 / .95)`), with a stronger edge and brighter inactive tabs
// for Increase Contrast.
export function dockSurface(
  glassAvailable: boolean,
  reduceTransparency: boolean,
  highContrast: boolean,
): Surface {
  const glass = glassAvailable && !reduceTransparency && !highContrast;
  if (glass)
    return {
      glass,
      fill: null,
      border: "rgba(255,255,255,0.14)",
      inactive: "#d3cbc1", // Glass: the web's --text-3 is too faint over a bright poster seen through glass
      active: "#fffaf1",
    };
  return {
    glass,
    fill:
      reduceTransparency || highContrast ? "#211d19" : "rgba(33,29,25,0.95)",
    border: highContrast ? "rgba(255,255,255,0.6)" : "rgba(255,255,255,0.1)",
    inactive: highContrast ? "#efe8e2" : "#b5aba0", // Solid dock
    active: "#fffaf1", // Selected tab
  };
}
