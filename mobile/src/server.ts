import { Origin } from "./navigation";
import { Film, watchPoint } from "./player";

// The film's server calls while Apple's player plays it (README "Native player", the merge desk's review of #418,
// S3: the lead's decision). The web view sleeps when the phone is locked or in Picture in Picture, and iOS may end
// it, so the app makes these calls itself, as the web player would make them:
// - the watch point, PUT /api/playback/{id}: every SAVE_MS while it plays, at once on a pause, seek, end or close,
//   never before the first frame (the resume point is placed by then), one at a time and a failed one again later;
// - still watching, GET /api/media/hls/{session}/stats: every PLAYING_MS while it plays and PAUSED_MS while it's
//   paused (a converted session ends after 75 s with no ask: transcode.HLS_IDLE_SECONDS);
// - the session's end, DELETE /api/media/hls/{session}, once, on close or when the page moves on.
// With the web view's own sign-in cookie (shared with the app) and the session's CSRF token, which the app reads from
// GET /api/auth/session itself: no token crosses the bridge. If that check fails (no cookie reaches the app, or the
// server refuses a call), the page makes the calls instead (`owner: "page"`): one owner at a time, never both.
export const SAVE_MS = 5000,
  PLAYING_MS = 10000,
  PAUSED_MS = 30000;
export type Answer = { ok: boolean; status: number; json(): Promise<any> };
export type Fetch = (
  url: string,
  init?: Record<string, unknown>,
) => Promise<Answer>;

export class FilmServer {
  owner: "unknown" | "app" | "page" = "unknown";
  private csrf = "";
  private framed = false;
  private ended = false;
  private savedAt = 0;
  private askedAt = 0;
  private chain: Promise<void> = Promise.resolve();
  pending: number | null = null;
  credits: number | null;

  constructor(
    private origin: Origin,
    private film: Film,
    private fetcher: Fetch,
    // The page saves `t` (the app can't); the session another screen took or the server ended.
    private toPage: (t: number) => void,
    private gone: () => void,
    private now: () => number = () => Date.now(),
  ) {
    this.credits = film.credits;
  }

  private call(
    path: string,
    init: Record<string, unknown> = {},
  ): Promise<Answer> {
    return this.fetcher(this.origin + path, {
      credentials: "include",
      cache: "no-store",
      ...init,
    });
  }

  // Who makes the calls: the app once the server knows its cookie, else the page.
  async start(): Promise<void> {
    try {
      const r = await this.call("/api/auth/session");
      const s = r.ok ? await r.json() : null;
      if (
        s?.authenticated === true &&
        typeof s.csrf_token === "string" &&
        s.csrf_token
      ) {
        this.csrf = s.csrf_token;
        this.owner = "app";
        return;
      }
    } catch {
      /* no answer: the page */
    }
    this.owner = "page";
  }

  first(): void {
    this.framed = true;
  }

  // Every few seconds and at each time update: saves while playing, still watching playing or paused.
  tick(t: number, playing: boolean): void {
    if (this.owner !== "app" || this.ended) return;
    const now = this.now();
    if (
      this.framed &&
      (this.pending !== null || (playing && now - this.savedAt >= SAVE_MS))
    )
      void this.save(this.pending ?? t);
    if (
      this.film.session &&
      now - this.askedAt >= (playing ? PLAYING_MS : PAUSED_MS)
    ) {
      this.askedAt = now;
      this.call(`/api/media/hls/${this.film.session}/stats?playing=${playing}`)
        .then((r) => {
          // The server's own words for a session another screen took, or one it ended: as the web player, the page
          // starts the film again there (and says so).
          if (r.status === 404 && !this.ended) this.gone();
        })
        .catch(() => {});
    }
  }

  // The watch point now, after any save still in flight (in order, so an old answer never wins). False when the app
  // doesn't make this call (the page does, or nothing is placed yet).
  save(t: number): Promise<boolean> {
    if (this.owner !== "app" || !this.framed || !this.film.duration)
      return Promise.resolve(false);
    this.savedAt = this.now();
    this.pending = null;
    this.chain = this.chain.then(() => this.put(t));
    return this.chain.then(() => true);
  }

  private async put(t: number): Promise<void> {
    if (this.owner !== "app") return this.toPage(t); // refused meanwhile: the page saves it
    try {
      const r = await this.call(`/api/playback/${this.film.id}`, {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": this.csrf,
        },
        body: JSON.stringify({
          position: watchPoint(
            this.film.offset + t,
            this.film.duration,
            this.credits,
          ),
          duration: this.film.duration,
          observed_at: (this.now() + this.film.clock) / 1000,
        }),
      });
      if (r.status === 401 || r.status === 403) {
        this.owner = "page";
        this.toPage(t);
      } else if (!r.ok) this.pending ??= t;
    } catch {
      this.pending ??= t; // no answer: again at the next tick
    }
  }

  // The last save and the session's end, once (close, or the page moving on). Resolves when both are answered.
  async end(t: number): Promise<void> {
    if (this.ended) return;
    if (this.owner === "app") {
      await this.save(t);
      this.ended = true;
      if (this.film.session)
        await this.call(`/api/media/hls/${this.film.session}`, {
          method: "DELETE",
          headers: { "X-CSRF-Token": this.csrf },
        }).catch(() => {});
    }
    this.ended = true;
  }
}
