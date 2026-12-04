import { isOrigin, Origin, trustedPage } from "./navigation";

// The app's own film player (README "Native player", build 6 on). The website still starts every film (Play, Get &
// play's words, retries, the screens card); when its playlist is ready it hands the app one message, and the app
// plays it in Apple's player (Picture in Picture by itself, the lock screen, AirPlay). While Apple's player plays,
// the app makes the film's server calls itself (src/server.ts: the watch point, still watching, the session's end),
// because the web view sleeps when the phone is locked or in Picture in Picture and iOS may end it. The page keeps
// the title, the next episode, the subtitles and the start, and tells the app as it learns them (`meta`).
//
// Every message is checked here before it reaches the player: only from the open server's own page (the message's
// url is the posting frame's own, so a trailer frame's post is refused too), only a stream on that server, every
// field bounded. The stream needs no new credential: a whole film's playlist already carries the server's short
// playback token (made for AirPlay), and anything else uses the website's own sign-in cookie, which the web view
// shares with the app (`sharedCookiesEnabled`).

export type Film = {
  src: string; // absolute, on the open server, under /api/media/
  title: string;
  sub: string; // "S1 E3 · Pilot", or ""
  art: string | null; // absolute, on the open server
  at: number; // where the stream starts playing, in its own seconds
  paused: boolean;
  next: string | null; // the next episode's words, when the page has one
  nextAt: number | null; // from when (stream seconds) the next episode is offered; null: the last NEXT_SHOWN_S
  // The film's server calls (src/server.ts): its media id, the HLS session (none for a direct file), where the
  // stream starts in the film, the film's length, the server clock's offset (ms) and where its credits start.
  id: number;
  session: string | null;
  offset: number;
  duration: number;
  clock: number;
  credits: number | null;
};
export type Meta = Partial<
  Pick<Film, "title" | "sub" | "next" | "nextAt" | "credits">
>;
export type SubTrack = { id: string; label: string };
export type Subs = { list: SubTrack[]; on: string | null };
export type Cue = { start: number; end: number; text: string };
export type FromPage =
  | ({ type: "play" } & Film)
  | ({ type: "meta" } & Meta)
  | ({ type: "subs" } & Subs)
  // `add`: these cues join the ones held for the track (a window of a track still being read), else they replace them.
  | { type: "cues"; id: string; cues: Cue[]; shift: number; add: boolean }
  // The page moves on by itself (the next episode starts on the page, or the web player takes a copy back).
  | { type: "stop" };

// Bounds: a play message is a few hundred bytes; a whole film's subtitles are about 100 KB of WebVTT.
const MAX_MESSAGE = 4096,
  MAX_SUBS_MESSAGE = 16384,
  MAX_CUES_MESSAGE = 2_000_000,
  MAX_TRACKS = 60;
export const MAX_CUES = 20000;

// Printable words only, cut to `max`: titles reach the lock screen and Control Center.
function words(value: unknown, max: number): string | null {
  if (typeof value !== "string") return null;
  return value
    .replace(/[\u0000-\u001f\u007f]/g, " ")
    .trim()
    .slice(0, max);
}
const seconds = (value: unknown): number | null =>
  typeof value === "number" &&
  Number.isFinite(value) &&
  value >= 0 &&
  value <= 1e6
    ? value
    : null;
const SESSION = /^[A-Za-z0-9_-]{1,64}$/;

// A path or URL the page gave, made absolute: only on the open server, never with a user or password in it.
export function serverUrl(
  value: unknown,
  origin: Origin,
  path: string,
): string | null {
  if (typeof value !== "string" || !value || value.length > 2048) return null;
  try {
    const u = new URL(value, origin + "/");
    if (
      u.origin !== origin ||
      u.username ||
      u.password ||
      !u.pathname.startsWith(path)
    )
      return null;
    return u.toString();
  } catch {
    return null;
  }
}

function meta(x: any): Meta | null {
  const out: Meta = {};
  if ("title" in x) {
    const title = words(x.title, 200);
    if (!title) return null;
    out.title = title;
  }
  if ("sub" in x) out.sub = words(x.sub, 200) ?? "";
  if ("next" in x)
    out.next = x.next == null ? null : words(x.next, 120) || null;
  for (const key of ["nextAt", "credits"] as const)
    if (key in x) {
      if (x[key] == null) out[key] = null;
      else if (seconds(x[key]) === null) return null;
      else out[key] = x[key];
    }
  return out;
}

export function parsePlayer(
  data: string,
  url: string,
  origin: Origin,
): FromPage | null {
  if (
    !isOrigin(origin) ||
    !trustedPage(url, origin) ||
    typeof data !== "string"
  )
    return null;
  if (data.length > MAX_CUES_MESSAGE) return null;
  let x: any;
  try {
    x = JSON.parse(data);
  } catch {
    return null;
  }
  if (!x || typeof x !== "object") return null;
  if (x.type === "play") {
    if (data.length > MAX_MESSAGE) return null;
    const src = serverUrl(x.src, origin, "/api/media/");
    const title = words(x.title, 200);
    const at = seconds(x.at ?? 0);
    const m = meta({ next: x.next, nextAt: x.nextAt, credits: x.credits });
    const offset = seconds(x.offset ?? 0),
      duration = seconds(x.duration ?? 0);
    const id = Number.isSafeInteger(x.id) && x.id > 0 ? (x.id as number) : null;
    const session =
      x.session == null
        ? null
        : SESSION.test(x.session)
          ? (x.session as string)
          : undefined;
    const clock =
      typeof x.clock === "number" &&
      Number.isFinite(x.clock) &&
      Math.abs(x.clock) <= 1e10
        ? x.clock
        : 0;
    if (
      !src ||
      title === null ||
      at === null ||
      !m ||
      offset === null ||
      duration === null ||
      !id ||
      session === undefined
    )
      return null;
    const art = x.art == null ? null : serverUrl(x.art, origin, "/api/");
    return {
      type: "play",
      src,
      title,
      sub: words(x.sub, 200) ?? "",
      art,
      at,
      paused: x.paused === true,
      next: m.next ?? null,
      nextAt: m.nextAt ?? null,
      credits: m.credits ?? null,
      id,
      session,
      offset,
      duration,
      clock,
    };
  }
  if (x.type === "meta") {
    if (data.length > MAX_MESSAGE) return null;
    const m = meta(x);
    return m && { type: "meta", ...m };
  }
  if (x.type === "subs") {
    if (
      data.length > MAX_SUBS_MESSAGE ||
      !Array.isArray(x.list) ||
      x.list.length > MAX_TRACKS
    )
      return null;
    const list: SubTrack[] = [];
    for (const t of x.list) {
      const id = words(t?.id, 64),
        label = words(t?.label, 80);
      if (!id || !label) return null;
      list.push({ id, label });
    }
    const on = x.on == null ? null : words(x.on, 64);
    return {
      type: "subs",
      list,
      on: on && list.some((t) => t.id === on) ? on : null,
    };
  }
  if (x.type === "cues") {
    const id = words(x.id, 64);
    if (!id || typeof x.vtt !== "string") return null;
    const shift =
      typeof x.shift === "number" &&
      Number.isFinite(x.shift) &&
      Math.abs(x.shift) <= 1e6
        ? x.shift
        : 0;
    return {
      type: "cues",
      id,
      cues: uniqueCues(parseVtt(x.vtt)).slice(0, MAX_CUES),
      shift,
      add: x.add === true,
    };
  }
  if (x.type === "stop")
    return data.length <= MAX_MESSAGE ? { type: "stop" } : null;
  return null;
}

// The website's own reading of WebVTT (app.js parseVtt): text only, tags dropped, never markup.
export function parseVtt(text: string): Cue[] {
  const stamp = (v: string) =>
    v
      .trim()
      .replace(",", ".")
      .split(":")
      .map(Number)
      .reduce((total, n) => total * 60 + n, 0);
  const list: Cue[] = [];
  for (const block of text.replace(/\r/g, "").split(/\n{2,}/)) {
    const lines = block.split("\n");
    const at = lines.findIndex((line) => line.includes("-->"));
    if (at < 0) continue;
    const [from, to] = lines[at].split("-->");
    const start = stamp(from),
      end = stamp((to ?? "").trim().split(/\s+/)[0] ?? "");
    const body = lines
      .slice(at + 1)
      .map((line) =>
        line
          .replace(/<[^>]*>/g, "")
          .replace(/\{[^}]*\}/g, "")
          .trim(),
      )
      .filter(Boolean);
    if (Number.isFinite(start) && end > start && body.length)
      list.push({ start, end, text: body.join("\n") });
  }
  return list.sort((a, b) => a.start - b.start);
}

// Windows of a track overlap: each cue once, in start order (the web player's mergeSubs key).
export function uniqueCues(cues: Cue[]): Cue[] {
  const seen = new Set<string>();
  return cues
    .filter((c) => {
      const key = `${Math.round(c.start * 1000)}|${Math.round(c.end * 1000)}|${c.text}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    })
    .sort((a, b) => a.start - b.start);
}
// The cues held for a track after a message: a window joins them, a whole track replaces them; never past MAX_CUES.
export const mergeCues = (held: Cue[], got: Cue[], add: boolean): Cue[] =>
  (add ? uniqueCues([...held, ...got]) : got).slice(0, MAX_CUES);

// The words on screen at film time `t`: every cue that has started and not ended (at most the 8 before).
export function cueAt(cues: Cue[], t: number): string {
  let lo = 0,
    hi = cues.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (cues[mid].start <= t) lo = mid + 1;
    else hi = mid;
  }
  const active: string[] = [];
  for (let i = lo - 1; i >= 0 && i >= lo - 8; i--)
    if (cues[i].end > t) active.unshift(cues[i].text);
  return active.join("\n");
}

// The web player's watch point (app.js watchPoint, upNextFrom's credits rule): once the closing credits have
// started, the episode is watched, so closing there takes it off Continue watching.
export const UP_NEXT_FLOOR = 0.85;
export function watchPoint(
  t: number,
  end: number,
  creditsAt: number | null,
): number {
  const at = Math.min(t, end);
  if (creditsAt == null || !Number.isFinite(creditsAt)) return at;
  const credits =
    end > 120 &&
    creditsAt <= end - 10 &&
    end - creditsAt <= 600 &&
    creditsAt >= end * UP_NEXT_FLOOR;
  return credits && at >= creditsAt ? end : at;
}

// What the app tells the page. `t` is the stream's own time; the page adds where the stream starts in the film.
// `page`: the app can't make the film's server calls (its sign-in check failed), so the page saves this one.
export type ToPage =
  | { type: "time"; t: number; playing: boolean; page?: boolean }
  | {
      type: "pause" | "seek" | "ended" | "close" | "next";
      t: number;
      page?: boolean;
    }
  | { type: "first" | "taken" | "touch" | "stopped" }
  | { type: "failed"; t: number; error: string }
  | { type: "sub"; id: string | null };
const TIMED = ["time", "pause", "seek", "ended", "close", "next", "failed"];
const PLAIN = ["first", "taken", "touch", "stopped"];

// Expo's error words can quote the stream's address (with its playback token): never past the app.
export const errorWords = (text: unknown) =>
  String(text ?? "")
    .replace(/[a-z][a-z0-9+.-]*:\/\/\S+/gi, "<address>")
    .replace(/playback_token=\S+/gi, "<token>")
    .replace(/[\u0000-\u001f]/g, " ")
    .slice(0, 150);

export function playerScript(event: ToPage, origin: Origin): string {
  if (!isOrigin(origin)) throw new Error("Unknown server");
  let out: Record<string, unknown>;
  if (PLAIN.includes(event.type)) out = { type: event.type };
  else if (event.type === "sub")
    out = {
      type: "sub",
      id: event.id === null ? null : String(event.id).slice(0, 64),
    };
  else if (TIMED.includes(event.type)) {
    const e = event as {
      type: string;
      t: number;
      playing?: boolean;
      page?: boolean;
      error?: string;
    };
    const t = Number.isFinite(e.t) && e.t > 0 ? Math.round(e.t * 100) / 100 : 0;
    out = { type: e.type, t };
    if (e.type === "time") out.playing = e.playing === true;
    if (e.page === true) out.page = true;
    if (e.type === "failed") out.error = errorWords(e.error);
  } else throw new Error("Unknown event");
  return `if(location.origin===${JSON.stringify(origin)} && location.pathname==='/'){window.__clearView?.player(${JSON.stringify(out)});}true;`;
}

// The next episode is offered from the page's `nextAt` (its end card's), else in the last NEXT_SHOWN_S, and at the end.
export const NEXT_SHOWN_S = 120;
export const nextShown = (
  film: Film | null,
  t: number,
  duration: number,
  ended: boolean,
) =>
  !!film?.next &&
  (ended ||
    (film.nextAt != null
      ? t >= film.nextAt
      : duration > 0 && duration - t <= NEXT_SHOWN_S));
// A jump in the stream's time that playing can't explain is a seek (saved at once, as the web player does).
export const seeked = (from: number, to: number, elapsedS: number) =>
  Math.abs(to - from - elapsedS) > 3;
