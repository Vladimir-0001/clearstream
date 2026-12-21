import React, { useEffect, useState } from "react";
import {
  AccessibilityInfo,
  Platform,
  Pressable,
  StyleSheet,
  View,
  type PressableProps,
} from "react-native";
import { GlassView, isLiquidGlassAvailable } from "expo-glass-effect";
import { dockSurface } from "./tabs";

const glassAvailable = (() => {
  try {
    return Platform.OS === "ios" && isLiquidGlassAvailable();
  } catch {
    return false;
  }
})();

// Reduce Transparency and Increase Contrast are the person's own words: the glass gives way to a solid surface.
export function useSurface() {
  const [reduce, setReduce] = useState(true);
  const [contrast, setContrast] = useState(true);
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

// Keep the press target and VoiceOver element mounted across material changes.
export function GlassAction({
  children,
  ...props
}: Omit<PressableProps, "children" | "style"> & { children: React.ReactNode }) {
  const surface = useSurface();
  return (
    <Pressable
      accessibilityRole="button"
      {...props}
      style={({ pressed }) => ({
        opacity: props.disabled ? 0.5 : pressed ? 0.78 : 1,
      })}
    >
      {surface.glass ? (
        <GlassView
          glassEffectStyle="regular"
          colorScheme="dark"
          isInteractive
          style={styles.action}
        >
          {children}
        </GlassView>
      ) : (
        <View
          style={[
            styles.action,
            {
              backgroundColor: surface.fill ?? undefined,
              borderWidth: 1,
              borderColor: surface.border,
            },
          ]}
        >
          {children}
        </View>
      )}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  action: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 8,
    minHeight: 48,
    paddingHorizontal: 20,
    paddingVertical: 10,
    borderRadius: 24,
    overflow: "hidden",
  },
});
