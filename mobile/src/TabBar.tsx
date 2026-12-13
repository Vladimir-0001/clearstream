import { palette } from "./palette";
import React, { useEffect, useRef, useState } from "react";
import {
  AccessibilityInfo,
  Animated,
  Easing,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";
import Svg, { Path, Rect } from "react-native-svg";
import { GlassView, isLiquidGlassAvailable } from "expo-glass-effect";
import { Route } from "./navigation";
import { DOCK, dockSurface, PLUG, Prim, selectedTab, TABS } from "./tabs";

// The site's mobile dock (src/tabs.ts has its measurements), floating over the page, in the real iOS Liquid Glass
// material on iOS 26 and up and the web's own solid dock elsewhere. The page scrolls under it: the shell lets the
// WebView run to the bottom edge, and the site's own padding (--tabbar-h) keeps the last row clear of it.
const glassAvailable = (() => {
  try {
    return Platform.OS === "ios" && isLiquidGlassAvailable();
  } catch {
    return false;
  }
})();

function Icon({
  prims,
  color,
  selected,
}: {
  prims: Prim[];
  color: string;
  selected: boolean;
}) {
  return (
    <Svg
      width={DOCK.iconSize}
      height={DOCK.iconSize}
      viewBox="0 0 24 24"
      fill="none"
      stroke={color}
      strokeWidth={selected ? DOCK.selectedStrokeWidth : DOCK.strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {prims.map((p, i) =>
        p.t === "path" ? (
          <Path key={i} d={p.d} />
        ) : (
          <Rect
            key={i}
            x={p.x}
            y={p.y}
            width={p.width}
            height={p.height}
            rx={p.rx}
          />
        ),
      )}
    </Svg>
  );
}

// Reduce Transparency and Increase Contrast are the person's own words: the glass gives way to a solid surface.
function useSurface() {
  const [reduce, setReduce] = useState(false);
  const [contrast, setContrast] = useState(false);
  useEffect(() => {
    if (Platform.OS !== "ios") return;
    AccessibilityInfo.isReduceTransparencyEnabled().then(setReduce, () => {});
    AccessibilityInfo.isDarkerSystemColorsEnabled().then(setContrast, () => {});
    const a = AccessibilityInfo.addEventListener(
      "reduceTransparencyChanged",
      setReduce,
    );
    const b = AccessibilityInfo.addEventListener(
      "darkerSystemColorsChanged",
      setContrast,
    );
    return () => {
      a.remove();
      b.remove();
    };
  }, []);
  return dockSurface(glassAvailable, reduce, contrast);
}

// Signed out the page has no account menu and no dock: this small pill, in the dock's own material and place, opens
// the Servers sheet so a person is never stranded on a server they can't sign in to (src/tabs.ts serversPillVisible).
export function ServersPill({
  visible,
  bottomInset,
  label,
  onPress,
}: {
  visible: boolean;
  bottomInset: number;
  label: string;
  onPress: () => void;
}) {
  const surface = useSurface();
  if (!visible) return null;
  const content = (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      onPress={onPress}
      style={({ pressed }) => [s.pillButton, pressed && s.pressed]}
    >
      <Icon prims={PLUG} color={surface.active} selected={false} />
      <Text
        numberOfLines={1}
        maxFontSizeMultiplier={1.15}
        style={[s.pillLabel, { color: surface.active }]}
      >
        {label}
      </Text>
    </Pressable>
  );
  return (
    <View
      pointerEvents="box-none"
      style={[s.pillWrap, { bottom: DOCK.float + bottomInset }]}
    >
      {surface.glass ? (
        <GlassView
          glassEffectStyle="regular"
          colorScheme="dark"
          style={s.pillSurface}
        >
          {content}
        </GlassView>
      ) : (
        <View
          style={[
            s.pillSurface,
            {
              backgroundColor: surface.fill ?? undefined,
              borderColor: surface.border,
              borderWidth: StyleSheet.hairlineWidth * 2,
            },
            s.shadow,
          ]}
        >
          {content}
        </View>
      )}
    </View>
  );
}

export function TabBar({
  route,
  visible,
  bottomInset,
  onSelect,
}: {
  route: Route;
  visible: boolean;
  bottomInset: number;
  onSelect: (route: Route) => void;
}) {
  const surface = useSurface();

  const selected = selectedTab(route);
  const [width, setWidth] = useState(0);
  const slot = (width - DOCK.pad * 2) / TABS.length;
  // One pill glides to the tapped tab (the web: "no switching animations on the dock"), and fades if no tab is selected.
  const x = useRef(new Animated.Value(Math.max(selected, 0))).current;
  const shown = useRef(new Animated.Value(selected >= 0 ? 1 : 0)).current;
  useEffect(() => {
    if (selected >= 0)
      Animated.timing(x, {
        toValue: selected,
        duration: DOCK.slide,
        easing: Easing.out(Easing.cubic),
        useNativeDriver: true,
      }).start();
    Animated.timing(shown, {
      toValue: selected >= 0 ? 1 : 0,
      duration: 150,
      useNativeDriver: true,
    }).start();
  }, [selected]);
  // The dock fades in and out as dialogs, the menu and the keyboard come and go; it takes no touches while away.
  const presence = useRef(new Animated.Value(visible ? 1 : 0)).current;
  const [mounted, setMounted] = useState(visible);
  useEffect(() => {
    if (visible) setMounted(true);
    Animated.timing(presence, {
      toValue: visible ? 1 : 0,
      duration: visible ? 180 : 120,
      useNativeDriver: true,
    }).start(({ finished }) => {
      if (finished && !visible) setMounted(false);
    });
  }, [visible]);
  if (!mounted) return null;

  const body = (
    <View
      style={s.inner}
      onLayout={({ nativeEvent }) => setWidth(nativeEvent.layout.width)}
    >
      <Animated.View
        pointerEvents="none"
        style={[
          s.pill,
          {
            width: slot > 0 ? slot : 0,
            opacity: shown,
            transform: [{ translateX: Animated.multiply(x, slot) }],
          },
        ]}
      />
      {TABS.map((tab, i) => {
        const on = i === selected;
        const color = on ? surface.active : surface.inactive;
        return (
          <Pressable
            key={tab.route}
            accessibilityRole="tab"
            accessibilityLabel={tab.title}
            accessibilityState={{ selected: on }}
            onPress={() => onSelect(tab.route)}
            style={({ pressed }) => [s.tab, pressed && s.pressed]}
          >
            <Icon
              prims={tab.prims}
              color={on ? palette.accent : color}
              selected={on}
            />
            <Text
              numberOfLines={1}
              maxFontSizeMultiplier={1.15}
              style={[s.label, { color }]}
            >
              {tab.title}
            </Text>
          </Pressable>
        );
      })}
    </View>
  );
  return (
    <Animated.View
      accessibilityRole="tablist"
      pointerEvents={visible ? "box-none" : "none"}
      style={[
        s.dock,
        { bottom: DOCK.float + bottomInset, opacity: presence },
        // The glass draws its own edge and shadow; the solid dock has the web's.
        surface.glass
          ? undefined
          : {
              backgroundColor: surface.fill ?? undefined,
              borderColor: surface.border,
              borderWidth: StyleSheet.hairlineWidth * 2,
              ...s.shadow,
            },
      ]}
    >
      {surface.glass ? (
        <GlassView
          glassEffectStyle="regular"
          colorScheme="dark"
          style={s.glass}
        >
          {body}
        </GlassView>
      ) : (
        body
      )}
    </Animated.View>
  );
}
const s = StyleSheet.create({
  dock: {
    position: "absolute",
    left: DOCK.side,
    right: DOCK.side,
    height: DOCK.height,
    borderRadius: DOCK.radius,
  },
  shadow: {
    shadowColor: "#000",
    shadowOpacity: 0.45,
    shadowRadius: 14,
    shadowOffset: { width: 0, height: 8 },
    elevation: 12,
  },
  glass: { flex: 1, borderRadius: DOCK.radius, overflow: "hidden" },
  inner: { flex: 1, flexDirection: "row", padding: DOCK.pad },
  pill: {
    position: "absolute",
    top: DOCK.pad,
    bottom: DOCK.pad,
    left: DOCK.pad,
    borderRadius: DOCK.pillRadius,
    backgroundColor: "rgba(255,255,255,0.12)",
  },
  tab: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    gap: 4,
    minHeight: 44,
  },
  pressed: { opacity: 0.6 },
  pillWrap: { position: "absolute", left: 0, right: 0, alignItems: "center" },
  pillSurface: { borderRadius: 22, overflow: "hidden" },
  pillButton: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    minHeight: 44,
    paddingHorizontal: 18,
  },
  pillLabel: { fontSize: 14, fontWeight: "600" },
  label: { fontSize: DOCK.labelSize, fontWeight: "600" },
});
