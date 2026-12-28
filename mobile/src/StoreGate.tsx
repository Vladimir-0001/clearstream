// The App Store version asks a server what it is each time it opens one, before its page loads: a saved server that was
// put back to an old version would otherwise show parts this app doesn't have (src/store.ts). Nothing in the family's app.
import React, { useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import * as SplashScreen from "expo-splash-screen";
import { ASK_AGAIN, useComeback } from "./comeback";
import { GlassAction } from "./Glass";
import { Server } from "./servers";
import {
  checkStoreServer,
  justPassed,
  SAVED_PROBLEMS,
  STORE,
  StoreCheck,
} from "./store";

type Props = {
  server: Server;
  onServers: () => void;
  onStop: () => void;
  children: React.ReactElement;
};
export function StoreGate(props: Props) {
  // Keyed by server: another server's answer never opens this one.
  return STORE ? <Gate key={props.server.origin} {...props} /> : props.children;
}

type Problem = Extract<StoreCheck, { ok: false }>["problem"];

function Gate({ server, onServers, onStop, children }: Props) {
  const [state, setState] = useState<"checking" | "open" | Problem>(() =>
    justPassed(server.origin) ? "open" : "checking",
  );
  const [turn, setTurn] = useState(0);
  const fresh = useRef(state === "open");
  useEffect(() => {
    if (fresh.current) {
      fresh.current = false;
      return;
    }
    const request = new AbortController();
    let mine = true;
    setState("checking");
    checkStoreServer(server.origin, fetch, undefined, request).then((found) => {
      if (!mine) return;
      if (found.ok) return setState("open");
      SplashScreen.hideAsync().catch(() => {});
      onStop();
      setState(found.problem);
    });
    return () => {
      mine = false;
      request.abort();
    };
  }, [server.origin, turn, onStop]);
  const waiting = state !== "open" && state !== "checking";
  useComeback(
    !waiting
      ? null
      : state === "unreachable"
        ? ASK_AGAIN.unreachable
        : ASK_AGAIN.other,
    async (request) => {
      const found = await checkStoreServer(
        server.origin,
        fetch,
        undefined,
        request,
      );
      if (!found.ok && !request.signal.aborted) setState(found.problem);
      return found.ok;
    },
    () => setState("open"),
  );
  if (state === "open") return children;
  if (state === "checking")
    return (
      <View style={[s.root, s.middle]}>
        <ActivityIndicator accessibilityLabel="Connecting" color="#fffaf1" />
      </View>
    );
  return (
    <View style={s.root}>
      <ScrollView contentContainerStyle={s.body}>
        <Text accessibilityRole="header" style={s.title}>
          {`Can’t open ${server.name}`}
        </Text>
        <Text accessibilityRole="alert" style={s.text}>
          {SAVED_PROBLEMS[state]}
        </Text>
        <Pressable
          accessibilityRole="button"
          onPress={() => setTurn(turn + 1)}
          style={s.primary}
        >
          <Text style={s.primaryText}>Try again</Text>
        </Pressable>
        <GlassAction accessibilityRole="button" onPress={onServers}>
          <Text style={s.secondaryText}>Servers</Text>
        </GlassAction>
      </ScrollView>
    </View>
  );
}

const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#0a0a0c" },
  middle: { alignItems: "center", justifyContent: "center" },
  body: {
    flexGrow: 1,
    justifyContent: "center",
    padding: 28,
    gap: 14,
    width: "100%",
    maxWidth: 500,
    alignSelf: "center",
  },
  title: { color: "#fffaf1", fontSize: 26, fontWeight: "700" },
  text: { color: "#d3cbc1", fontSize: 15, lineHeight: 22 },
  primary: {
    alignItems: "center",
    justifyContent: "center",
    minHeight: 50,
    borderRadius: 25,
    backgroundColor: "#fffaf1",
  },
  primaryText: { color: "#171411", fontSize: 16, fontWeight: "700" },
  secondaryText: { color: "#fffaf1", fontSize: 15, fontWeight: "600" },
});
