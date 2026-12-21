import React, { useEffect, useRef, useState } from "react";
import {
  AccessibilityInfo,
  Animated,
  AppState,
  Easing,
  Image,
  StyleSheet,
  useWindowDimensions,
  View,
} from "react-native";
import * as SplashScreen from "expo-splash-screen";

// The installed app owns the first frames. Set the web intro's existing tab flags
// before boot.js, including on a reload or when switching to another saved server.
export const nativeLaunch = (origin: string) => `(() => {
  if (location.origin !== ${JSON.stringify(origin)} || location.pathname !== '/') return;
  try {
    sessionStorage.setItem('staticIntro', '1');
    sessionStorage.setItem('csl', '1');
  } catch {}
})(); true;`;

const mark = require("../assets/wordmark.png");
// app.json's expo-splash-screen plugin: the same wordmark, LAUNCH_WIDTH pt wide, centred
// on LAUNCH_DARK. Change all three together (test/server-flow.test.ts checks them).
export const LAUNCH_WIDTH = 198;
export const LAUNCH_DARK = "#0b0b0f";
export const LAUNCH_MS = 1400;
const ratio = 66 / 501;

function useMarkSize() {
  const { width, height } = useWindowDimensions();
  const w = Math.min(width * 0.68, height * 0.76, 390);
  return { width: w, height: w * ratio };
}

export function WaitingMark() {
  return <Image source={mark} style={useMarkSize()} accessible={false} />;
}

// Sample an ease-out curve into interpolation stops, so the native driver keeps it.
const settleCurve = (t: number) => 1 - Math.pow(1 - t, 3);

// One native clock. The first frame is the system launch image itself (the wordmark at
// LAUNCH_WIDTH on LAUNCH_DARK), so hiding it changes no pixel. Then the picture locks
// like an analog set finding the signal: a short vertical hold, warm and cool fringes
// that split and settle, one faint scan line. The mark grows into the waiting mark's size
// and place (`settle` pt below centre, where Shell's loading view draws it), and the
// stage fades onto whatever is underneath.
export function LaunchSignal({
  done,
  settle = 0,
}: {
  done: () => void;
  settle?: number;
}) {
  const end = useMarkSize();
  const start = { width: LAUNCH_WIDTH, height: LAUNCH_WIDTH * ratio };
  const clock = useRef(new Animated.Value(0)).current;
  const [ready, setReady] = useState(false);
  const [motion, setMotion] = useState(false);

  useEffect(() => {
    let live = true;
    const skip = (enabled: boolean) => {
      if (enabled) done();
    };
    const reduced = AccessibilityInfo.addEventListener(
      "reduceMotionChanged",
      skip,
    );
    const reader = AccessibilityInfo.addEventListener(
      "screenReaderChanged",
      skip,
    );
    const state = AppState.addEventListener("change", (next) => {
      if (next !== "active") done();
    });
    // The native callback and the local image are optional. Never hold the
    // connection controls hostage to either one.
    const limit = setTimeout(done, 1950);
    if (AppState.currentState === "background") done();
    Promise.all([
      AccessibilityInfo.isReduceMotionEnabled(),
      AccessibilityInfo.isScreenReaderEnabled(),
    ])
      .then(([reduce, voice]) => {
        if (live) {
          if (reduce || voice) done();
          else setMotion(true);
        }
      })
      .catch(() => {
        if (live) done();
      });
    return () => {
      live = false;
      clearTimeout(limit);
      reduced.remove();
      reader.remove();
      state.remove();
    };
  }, [done]);

  useEffect(() => {
    if (!ready || !motion) return;
    const run = Animated.timing(clock, {
      toValue: 1,
      duration: LAUNCH_MS,
      easing: Easing.linear,
      useNativeDriver: true,
      isInteraction: false,
    });
    SplashScreen.hideAsync().catch(() => {});
    run.start(({ finished }) => {
      if (finished) done();
    });
    return () => run.stop();
  }, [ready, motion, clock, done]);

  const at = (times: number[], outputRange: number[]) =>
    clock.interpolate({
      inputRange: times.map((t) => t / LAUNCH_MS),
      outputRange,
      extrapolate: "clamp",
    });
  const eased = (from: number, to: number, value0: number, value1: number) => {
    const steps = [0, 0.15, 0.3, 0.45, 0.6, 0.75, 0.9, 1];
    return at(
      steps.map((p) => from + (to - from) * p),
      steps.map((p) => value0 + (value1 - value0) * settleCurve(p)),
    );
  };
  const grow = end.width / start.width;
  const fringe = (side: number) => ({
    tintColor: side < 0 ? "#88c8ed" : "#ff887b",
    opacity: at([120, 220, 520, 820], [0, 0.62, 0.4, 0]),
    transform: [
      {
        translateX: at(
          [120, 250, 380, 500, 620, 760],
          [0, 6 * side, -2.5 * side, 1.2 * side, -0.4 * side, 0],
        ),
      },
    ],
  });
  return (
    <Animated.View
      testID="cold-signal"
      pointerEvents="none"
      accessibilityElementsHidden
      style={[s.stage, { opacity: at([1100, LAUNCH_MS], [1, 0]) }]}
    >
      <Animated.View
        style={[
          start,
          {
            transform: [
              { translateY: eased(200, 1120, 0, settle) },
              { scale: eased(200, 1120, 1, grow) },
            ],
          },
        ]}
      >
        {[-1, 1].map((side) => (
          <Animated.Image
            key={side}
            source={mark}
            fadeDuration={0}
            style={[s.layer, start, fringe(side)]}
          />
        ))}
        <Animated.View
          style={[
            s.layer,
            start,
            {
              opacity: at([120, 200, 320], [1, 0.8, 1]),
              transform: [
                {
                  scaleY: at(
                    [120, 200, 300, 420, 540],
                    [1, 0.9, 1.04, 0.99, 1],
                  ),
                },
              ],
            },
          ]}
        >
          <Image
            testID="launch-mark"
            source={mark}
            onLoad={() => setReady(true)}
            onError={done}
            fadeDuration={0}
            style={start}
          />
        </Animated.View>
        <Animated.View
          style={[
            s.scan,
            {
              top: start.height / 2,
              opacity: at([180, 260, 480, 560], [0, 0.5, 0.5, 0]),
              transform: [
                {
                  translateY: at(
                    [180, 560],
                    [-start.height / 2 - 6, start.height / 2 + 6],
                  ),
                },
              ],
            },
          ]}
        />
      </Animated.View>
    </Animated.View>
  );
}

const s = StyleSheet.create({
  stage: {
    ...StyleSheet.absoluteFill,
    backgroundColor: LAUNCH_DARK,
    alignItems: "center",
    justifyContent: "center",
  },
  layer: { position: "absolute", left: 0, top: 0 },
  scan: {
    position: "absolute",
    left: -12,
    right: -12,
    height: 1.5,
    backgroundColor: "#fffaf1",
  },
});
