// The App Store version's first screen: what Static is, in plain words, for someone who has never heard of it. The
// demo comes first because it needs nothing. A button whose address the build doesn't have isn't shown.
import React, { useRef, useState } from "react";
import {
  ActivityIndicator,
  Image,
  Linking,
  Modal,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { ConnectScreen } from "./ConnectScreen";
import { GlassAction } from "./Glass";
import { normalizeAddress, Server } from "./servers";
import { checkStoreServer, DEMO, GUIDE, PRIVACY } from "./store";

export const WELCOME_WORDS = {
  title: "Your films, on your own server",
  text: "Static plays the films and shows you keep on a computer at home. That computer runs the free Static server; this app is the screen in your hand.",
  demo: "Try the demo",
  demoText: "Ten free films. Nothing to set up.",
  opening: "Opening the demo…",
  connect: "Connect to my server",
  guide: "How to set up a server",
  privacy: "Privacy",
  offline:
    "Can’t reach the demo. Check that your phone is online, then try again.",
  noDemo: "The demo isn’t answering right now. Try again in a moment.",
  noPage: "Couldn’t open that page.",
} as const;

export function Welcome({
  onConnected,
}: {
  onConnected: (server: Server) => void;
}) {
  const [connecting, setConnecting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // Two taps can arrive before React disables the button.
  const pending = useRef(false);
  const demo = DEMO && normalizeAddress(DEMO);
  const tryDemo = async () => {
    if (!demo || pending.current) return;
    pending.current = true;
    setBusy(true);
    setProblem(null);
    const found = await checkStoreServer(demo, fetch);
    pending.current = false;
    setBusy(false);
    if (found.ok) return onConnected({ name: "Demo", origin: found.origin });
    setProblem(
      found.problem === "unreachable"
        ? WELCOME_WORDS.offline
        : WELCOME_WORDS.noDemo,
    );
  };
  const open = (url: string | null) => {
    if (!url) return;
    setProblem(null);
    Linking.openURL(url).catch(() => setProblem(WELCOME_WORDS.noPage));
  };
  return (
    <SafeAreaView style={s.root}>
      <ScrollView contentContainerStyle={s.body}>
        <Image
          source={require("../assets/wordmark.png")}
          accessibilityLabel="Static"
          resizeMode="contain"
          style={{ width: 167, height: 22, marginBottom: 18 }}
        />
        <Text accessibilityRole="header" style={s.title}>
          {WELCOME_WORDS.title}
        </Text>
        <Text style={s.text}>{WELCOME_WORDS.text}</Text>
        {problem && (
          <Text accessibilityRole="alert" style={s.problem}>
            {problem}
          </Text>
        )}
        {demo && (
          <>
            <Pressable
              accessibilityRole="button"
              accessibilityHint={WELCOME_WORDS.demoText}
              accessibilityState={{ disabled: busy }}
              disabled={busy}
              onPress={tryDemo}
              style={[s.primary, busy && s.dim]}
            >
              {busy && <ActivityIndicator color="#171411" />}
              <Text style={s.primaryText}>
                {busy ? WELCOME_WORDS.opening : WELCOME_WORDS.demo}
              </Text>
            </Pressable>
            <Text style={s.note}>{WELCOME_WORDS.demoText}</Text>
          </>
        )}
        <GlassAction
          accessibilityRole="button"
          disabled={busy}
          onPress={() => setConnecting(true)}
        >
          <Text style={s.secondaryText}>{WELCOME_WORDS.connect}</Text>
        </GlassAction>
        {GUIDE && (
          <Pressable
            accessibilityRole="link"
            onPress={() => open(GUIDE)}
            style={s.link}
          >
            <Text style={s.linkText}>{WELCOME_WORDS.guide}</Text>
          </Pressable>
        )}
        {PRIVACY && (
          <Pressable
            accessibilityRole="link"
            onPress={() => open(PRIVACY)}
            style={s.link}
          >
            <Text style={s.linkText}>{WELCOME_WORDS.privacy}</Text>
          </Pressable>
        )}
      </ScrollView>
      <Modal
        visible={connecting}
        animationType="slide"
        presentationStyle="pageSheet"
        onRequestClose={() => setConnecting(false)}
      >
        <ConnectScreen
          onConnected={onConnected}
          onCancel={() => setConnecting(false)}
        />
      </Modal>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#0a0a0c" },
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
  text: { color: "#d3cbc1", fontSize: 15, lineHeight: 22, marginBottom: 10 },
  problem: { color: "#ff9b8f", fontSize: 14, lineHeight: 20 },
  primary: {
    flexDirection: "row",
    gap: 10,
    alignItems: "center",
    justifyContent: "center",
    minHeight: 50,
    borderRadius: 25,
    backgroundColor: "#fffaf1",
  },
  dim: { opacity: 0.5 },
  primaryText: { color: "#171411", fontSize: 16, fontWeight: "700" },
  note: { color: "#d3cbc1", fontSize: 14, textAlign: "center" },
  secondaryText: { color: "#fffaf1", fontSize: 15, fontWeight: "600" },
  link: { minHeight: 44, alignItems: "center", justifyContent: "center" },
  linkText: { color: "#d3cbc1", fontSize: 15, fontWeight: "600" },
});
