import React, { useEffect, useRef, useState } from "react";
import {
  ActionSheetIOS,
  ActivityIndicator,
  Image,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { useEventListener } from "expo";
import { useVideoPlayer, VideoView } from "expo-video";
import Ionicons from "@expo/vector-icons/Ionicons";
import { Origin } from "./navigation";
import { Cue, cueAt, Film, nextShown, seeked, Subs, ToPage } from "./player";
import { FilmServer, Fetch } from "./server";

// How often the app looks at the clock while a film is open: saves, still watching (also while paused, when Apple's
// player sends no time), and a touch passed on to the page at most this often.
const TICK_MS = 5000;

// The app's own film player (src/player.ts, README "Native player"). Apple's player and controls: the scrubber,
// ±10 s, Picture in Picture (and by itself on swiping home), AirPlay, the lock screen and Control Center. Over it,
// only what Apple's player has no place for: Close, the website's subtitles, and the next episode (in the page's
// own words). The film's server calls are the app's (src/server.ts); everything else it does is told to the page.
export function NativePlayer({
  origin,
  film,
  subs,
  cues,
  stop,
  tell,
  onClose,
}: {
  origin: Origin;
  film: Film;
  subs: Subs | null;
  cues: { cues: Cue[]; shift: number } | null;
  stop: number; // the page asked the app to step aside (a count: each new ask)
  tell: (event: ToPage) => void;
  onClose: () => void;
}) {
  const player = useVideoPlayer(null, (p) => {
    p.timeUpdateEventInterval = 0.5;
    p.showNowPlayingNotification = true; // the lock screen and Control Center
    p.staysActiveInBackground = true; // sound with the phone locked (UIBackgroundModes audio)
    p.allowsExternalPlayback = true; // AirPlay
    p.audioMixingMode = "doNotMix";
  });
  const [time, setTime] = useState(0);
  const [framed, setFramed] = useState(false);
  const [ended, setEnded] = useState(false);
  const [chrome, setChrome] = useState(true);
  const last = useRef({ t: 0, at: Date.now(), placed: false, src: "" });
  const server = useRef<FilmServer | null>(null);
  const touchedAt = useRef(0);
  const now = () => player.currentTime || 0;
  // A timed event to the page; `page` when the page, not the app, makes this film's server calls.
  const timed = (type: "pause" | "seek" | "ended", t: number) =>
    tell({ type, t, page: server.current?.owner === "page" });

  // A new film (or the next episode, or the same film after the page started it again): replace, then place it.
  useEffect(() => {
    void server.current?.end(now()); // a film replaced without a close: its session ends
    const s = new FilmServer(
      origin,
      film,
      fetch as unknown as Fetch,
      (t) => tell({ type: "pause", t, page: true }),
      () => tell({ type: "failed", t: now(), error: "session ended" }),
    );
    server.current = s;
    void s.start();
    last.current = { t: film.at, at: Date.now(), placed: false, src: film.src };
    setFramed(false);
    setEnded(false);
    player.replace({
      uri: film.src,
      metadata: {
        title: film.title,
        artist: film.sub || undefined,
        artwork: film.art ?? undefined,
      },
    });
    if (!film.paused) player.play();
    tell({ type: "taken" }); // the page's start watchdog: the app took the film
  }, [film.src]);
  // Where the credits start, once the page knows: closing in them counts as watched.
  useEffect(() => {
    if (server.current) server.current.credits = film.credits;
  }, [film.credits]);
  // Saves and still watching while the film is open, playing or paused.
  useEffect(() => {
    const timer = setInterval(
      () => server.current?.tick(now(), player.playing),
      TICK_MS,
    );
    return () => clearInterval(timer);
  }, []);
  // The page moves on (the next episode, or the web player takes the copy back): the last save and the session's
  // end first, then the page hears "stopped" and the player closes.
  useEffect(() => {
    if (!stop) return;
    player.pause();
    void (server.current?.end(now()) ?? Promise.resolve()).then(() => {
      tell({ type: "stopped" });
      onClose();
    });
  }, [stop]);

  useEventListener(player, "statusChange", ({ status, error }) => {
    if (status === "readyToPlay" && !last.current.placed) {
      last.current.placed = true;
      // A whole film's playlist starts itself at the resume point; a second seek there only adds a wait (the web
      // player's PLACED_NEAR rule).
      if (film.at > 0 && Math.abs(now() - film.at) > 1)
        player.currentTime = film.at;
    }
    if (status === "error")
      tell({ type: "failed", t: now(), error: error?.message ?? "" });
  });
  useEventListener(player, "timeUpdate", ({ currentTime }) => {
    const was = last.current,
      at = Date.now();
    const jumped =
      was.placed &&
      seeked(was.t, currentTime, player.playing ? (at - was.at) / 1000 : 0);
    last.current = { ...was, t: currentTime, at };
    setTime(currentTime);
    if (jumped) {
      timed("seek", currentTime);
      void server.current?.save(currentTime);
    }
    server.current?.tick(currentTime, player.playing);
    tell({
      type: "time",
      t: currentTime,
      playing: player.playing,
      page: server.current?.owner === "page",
    });
  });
  useEventListener(player, "playingChange", ({ isPlaying }) => {
    if (!isPlaying) {
      timed("pause", now());
      void server.current?.save(now());
    } else setEnded(false);
  });
  useEventListener(player, "playToEnd", () => {
    setEnded(true);
    setChrome(true);
    timed("ended", now());
    void server.current?.save(now());
  });

  // Close and the subtitles button hide with Apple's controls: 4 s after the last touch while it plays.
  useEffect(() => {
    if (!chrome || ended || !framed) return;
    const timer = setTimeout(() => setChrome(false), 4000);
    return () => clearTimeout(timer);
  }, [chrome, ended, framed, time > 0]);

  // Someone is watching: the page's autoplay cap starts again (the web player's `touched`).
  const touched = () => {
    setChrome(true);
    if (Date.now() - touchedAt.current < TICK_MS) return;
    touchedAt.current = Date.now();
    tell({ type: "touch" });
  };
  const leave = (type: "close" | "next") => {
    const t = now();
    player.pause();
    tell({ type, t, page: server.current?.owner === "page" });
    void server.current?.end(t);
    onClose(); // Next: the page starts the next episode with its own words, then hands it over again
  };
  const close = () => leave("close");
  const next = () => leave("next");
  const chooseSubs = () => {
    if (!subs?.list.length) return;
    const options = ["Off", ...subs.list.map((t) => t.label), "Cancel"];
    const pick = (i: number) => {
      if (i === options.length - 1) return;
      tell({ type: "sub", id: i === 0 ? null : subs.list[i - 1].id });
    };
    if (Platform.OS === "ios")
      ActionSheetIOS.showActionSheetWithOptions(
        {
          options,
          cancelButtonIndex: options.length - 1,
          title: "Subtitles",
          userInterfaceStyle: "dark",
        },
        pick,
      );
  };
  // The cues are on the film's clock: the page says what to add to this stream's (where it starts, and the nudge).
  const words = cues?.cues.length ? cueAt(cues.cues, time + cues.shift) : "";
  const showNext = nextShown(film, time, player.duration, ended);
  return (
    <View style={s.root} onTouchStart={touched}>
      <VideoView
        style={StyleSheet.absoluteFill}
        player={player}
        nativeControls
        contentFit="contain"
        allowsPictureInPicture
        startsPictureInPictureAutomatically
        allowsVideoFrameAnalysis={false}
        onFirstFrameRender={() => {
          setFramed(true);
          server.current?.first();
          tell({ type: "first" });
        }}
      />
      {!framed && (
        <View style={s.starting} pointerEvents="none">
          {film.art && (
            <Image
              source={{ uri: film.art }}
              style={s.art}
              resizeMode="cover"
              blurRadius={2}
            />
          )}
          <ActivityIndicator color="#f4f5f0" size="large" />
        </View>
      )}
      {!!words && (
        <View style={s.subs} pointerEvents="none">
          <Text style={s.subsText}>{words}</Text>
        </View>
      )}
      {(chrome || !framed) && (
        <View style={s.top} pointerEvents="box-none">
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="Close player"
            onPress={close}
            style={s.button}
            hitSlop={8}
          >
            <Ionicons name="chevron-down" size={26} color="#f4f5f0" />
          </Pressable>
          <View style={s.heading} pointerEvents="none">
            <Text numberOfLines={1} style={s.title}>
              {film.title}
            </Text>
            {!!film.sub && (
              <Text numberOfLines={1} style={s.sub}>
                {film.sub}
              </Text>
            )}
          </View>
          {!!subs?.list.length && (
            <Pressable
              accessibilityRole="button"
              accessibilityLabel={`Subtitles: ${subs.list.find((t) => t.id === subs.on)?.label ?? "Off"}`}
              onPress={chooseSubs}
              style={s.button}
              hitSlop={8}
            >
              <Ionicons
                name={subs.on ? "chatbox-ellipses" : "chatbox-ellipses-outline"}
                size={23}
                color="#f4f5f0"
              />
            </Pressable>
          )}
        </View>
      )}
      {showNext && (
        <Pressable
          accessibilityRole="button"
          accessibilityLabel={film.next ?? undefined}
          onPress={next}
          style={s.next}
        >
          <Ionicons name="play-skip-forward" size={18} color="#101210" />
          <Text numberOfLines={1} style={s.nextText}>
            {film.next}
          </Text>
        </Pressable>
      )}
    </View>
  );
}

const s = StyleSheet.create({
  root: { ...StyleSheet.absoluteFill, backgroundColor: "#000" },
  starting: {
    ...StyleSheet.absoluteFill,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: "#000",
  },
  art: { ...StyleSheet.absoluteFill, opacity: 0.45 },
  top: {
    position: "absolute",
    top: 12,
    left: 16,
    right: 16,
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
  },
  button: {
    width: 44,
    height: 44,
    borderRadius: 22,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: "#00000080",
  },
  heading: { flex: 1, minWidth: 0 },
  title: { color: "#f4f5f0", fontSize: 16, fontWeight: "600" },
  sub: { color: "#c5c9c6", fontSize: 12 },
  subs: {
    position: "absolute",
    left: 40,
    right: 40,
    bottom: 64,
    alignItems: "center",
  },
  subsText: {
    color: "#fff",
    fontSize: 20,
    fontWeight: "600",
    textAlign: "center",
    backgroundColor: "#000000a0",
    paddingHorizontal: 8,
    paddingVertical: 2,
    borderRadius: 4,
    overflow: "hidden",
  },
  next: {
    position: "absolute",
    right: 24,
    bottom: 76,
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    backgroundColor: "#f4f5f0",
    paddingHorizontal: 16,
    paddingVertical: 11,
    borderRadius: 8,
  },
  nextText: { color: "#101210", fontWeight: "700", fontSize: 15 },
});
