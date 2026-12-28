// A page that couldn't open comes back by itself: while it shows, the server is asked again every few seconds, and at once
// when the person returns to the app (Control Center, where Wi-Fi is switched on, counts). Quiet: the page stays as it is
// until the answer is good. Nothing is asked while the app is out of sight, and nobody but the person's own server.
import { useEffect, useRef } from "react";
import { AppState } from "react-native";

// No answer: soon. An answer that says "not now" (busy, being updated): give it room.
export const ASK_AGAIN = { unreachable: 5_000, other: 15_000 } as const;
// One automatic try of a page a minute, when the server answers but its page still doesn't open: no endless reloading.
export const PAGE_AGAIN = 60_000;

export function useComeback(
  // How long to wait between two asks, counted from the last answer; null: nothing to wait for.
  every: number | null,
  ask: (request: AbortController) => Promise<boolean>,
  back: () => void,
) {
  const latest = useRef({ ask, back });
  latest.current = { ask, back };
  useEffect(() => {
    if (every === null) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let request: AbortController | null = null;
    const stop = () => {
      clearTimeout(timer);
      request?.abort();
      request = null;
    };
    const wait = () => {
      timer = setTimeout(go, every);
    };
    const go = async () => {
      stop();
      const mine = (request = new AbortController());
      const good = await latest.current.ask(mine).catch(() => false);
      if (request !== mine) return; // left, or asked again since
      request = null;
      if (good) latest.current.back();
      else wait();
    };
    const sub = AppState.addEventListener("change", (next) => {
      if (next === "active") void go();
      else stop();
    });
    if (AppState.currentState !== "background") wait();
    return () => {
      sub.remove();
      stop();
    };
  }, [every]);
}
