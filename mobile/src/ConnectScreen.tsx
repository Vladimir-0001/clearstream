// "Connect to Static" (README "Connect the app to your server"): the first screen of a build with no preset server, and
// Servers → Add a server. Type the address or scan the code: it shows on another screen, in a browser (Settings →
// Devices → Connect your phone; inside this app that card has no code). The app checks it's a Clearstream
// (src/store.ts appCheck) before saving it.
import React, { useLayoutEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  Image,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { GlassAction } from "./Glass";
import { CameraView, useCameraPermissions } from "expo-camera";
import Ionicons from "@expo/vector-icons/Ionicons";
import {
  defaultName,
  normalizeAddress,
  scannedAddress,
  Server,
} from "./servers";
import { appCheck, PROBLEMS } from "./store";

export const CONNECT_WORDS = {
  title: "Connect to Static",
  text: "Type your server’s address. Or scan its code: open Static in a browser on another screen, then Settings → Devices → Connect your phone.",
  placeholder: "https://static.example.com",
  connect: "Connect",
  checking: "Checking…",
  scan: "Scan QR",
  scanHint:
    "The code is in Static on another screen: Settings → Devices → Connect your phone.",
  cameraOff:
    "Static needs the camera only to scan the code. Turn it on in your phone’s Settings, or type the address.",
  notAnAddress: "That code isn’t a Static address.",
} as const;

export function ConnectScreen({
  onConnected,
  onCancel,
}: {
  onConnected: (server: Server) => void;
  onCancel?: () => void;
}) {
  const [address, setAddress] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [scanning, setScanning] = useState(false);
  const [permission, requestPermission] = useCameraPermissions();
  // Native events can arrive together before React commits disabled or closes the camera.
  const pending = useRef<AbortController | null>(null);
  const scannerOpen = useRef(false);
  const stop = () => {
    scannerOpen.current = false;
    pending.current?.abort();
    pending.current = null;
  };
  useLayoutEffect(() => stop, []);
  const closeCamera = () => {
    scannerOpen.current = false;
    setScanning(false);
  };
  const connect = async (text: string) => {
    if (pending.current) return;
    const origin = normalizeAddress(text);
    if (!origin) return setProblem(PROBLEMS.invalid);
    const request = new AbortController();
    pending.current = request;
    setBusy(true);
    setProblem(null);
    const result = await appCheck(origin, fetch, undefined, request);
    if (pending.current !== request) return;
    pending.current = null;
    setBusy(false);
    if (!result.ok) return setProblem(PROBLEMS[result.problem]);
    onConnected({ name: defaultName(result.origin), origin: result.origin });
  };
  const scan = async () => {
    setProblem(null);
    const allowed = permission?.granted || (await requestPermission()).granted;
    if (allowed) {
      scannerOpen.current = true;
      setScanning(true);
    } else setProblem(CONNECT_WORDS.cameraOff);
  };
  return (
    <SafeAreaView style={s.root}>
      <KeyboardAvoidingView
        style={{ flex: 1 }}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <ScrollView
          contentContainerStyle={s.body}
          keyboardShouldPersistTaps="handled"
        >
          <Image
            source={require("../assets/wordmark.png")}
            accessibilityLabel="Static"
            resizeMode="contain"
            style={{ width: 167, height: 22, marginBottom: 18 }}
          />
          <Text accessibilityRole="header" style={s.title}>
            {CONNECT_WORDS.title}
          </Text>
          <Text style={s.text}>{CONNECT_WORDS.text}</Text>
          <TextInput
            accessibilityLabel="Server address"
            value={address}
            onChangeText={(t) => {
              setAddress(t);
              setProblem(null);
            }}
            onSubmitEditing={() => connect(address)}
            placeholder={CONNECT_WORDS.placeholder}
            placeholderTextColor="#b6aea6"
            autoCapitalize="none"
            autoCorrect={false}
            keyboardType="url"
            textContentType="URL"
            returnKeyType="go"
            editable={!busy}
            style={s.input}
          />
          {problem && (
            <Text accessibilityRole="alert" style={s.problem}>
              {problem}
            </Text>
          )}
          <Pressable
            accessibilityRole="button"
            accessibilityState={{ disabled: busy || !address.trim() }}
            disabled={busy || !address.trim()}
            onPress={() => connect(address)}
            style={[s.primary, (busy || !address.trim()) && s.dim]}
          >
            {busy && <ActivityIndicator color="#171411" />}
            <Text style={s.primaryText}>
              {busy ? CONNECT_WORDS.checking : CONNECT_WORDS.connect}
            </Text>
          </Pressable>
          <GlassAction
            accessibilityRole="button"
            disabled={busy}
            onPress={scan}
          >
            <Ionicons name="qr-code-outline" size={20} color="#fffaf1" />
            <Text style={s.secondaryText}>{CONNECT_WORDS.scan}</Text>
          </GlassAction>
          {onCancel && (
            <Pressable
              accessibilityRole="button"
              onPress={() => {
                stop();
                onCancel();
              }}
              style={s.cancel}
            >
              <Text style={s.cancelText}>Cancel</Text>
            </Pressable>
          )}
        </ScrollView>
      </KeyboardAvoidingView>
      <Modal
        visible={scanning}
        animationType="slide"
        onRequestClose={closeCamera}
      >
        <View style={s.scanner}>
          <CameraView
            style={StyleSheet.absoluteFill}
            facing="back"
            barcodeScannerSettings={{ barcodeTypes: ["qr"] }}
            onBarcodeScanned={
              scanning
                ? ({ data }) => {
                    if (!scannerOpen.current) return;
                    closeCamera();
                    const found = scannedAddress(data);
                    if (!found) return setProblem(CONNECT_WORDS.notAnAddress);
                    setAddress(found);
                    connect(found);
                  }
                : undefined
            }
          />
          <SafeAreaView style={s.scanFoot}>
            <Text style={s.scanHint}>{CONNECT_WORDS.scanHint}</Text>
            <GlassAction
              accessibilityRole="button"
              accessibilityLabel="Cancel scan"
              onPress={closeCamera}
            >
              <Text style={s.secondaryText}>Cancel</Text>
            </GlassAction>
          </SafeAreaView>
        </View>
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
  text: { color: "#d3cbc1", fontSize: 15, lineHeight: 22 },
  input: {
    marginTop: 8,
    minHeight: 50,
    borderRadius: 16,
    paddingHorizontal: 14,
    backgroundColor: "#211d19",
    color: "#fffaf1",
    fontSize: 16,
    borderWidth: 1,
    borderColor: "#58514c",
  },
  problem: { color: "#ff9b8f", fontSize: 14, lineHeight: 20 },
  primary: {
    flexDirection: "row",
    gap: 10,
    justifyContent: "center",
    alignItems: "center",
    backgroundColor: "#fffaf1",
    minHeight: 50,
    borderRadius: 25,
  },
  primaryText: { color: "#171411", fontWeight: "700", fontSize: 16 },
  dim: { opacity: 0.5 },
  secondaryText: { color: "#fffaf1", fontWeight: "600", fontSize: 15 },
  cancel: { alignItems: "center", padding: 10 },
  cancelText: { color: "#d3cbc1", fontWeight: "600" },
  scanner: { flex: 1, backgroundColor: "#000" },
  scanFoot: {
    position: "absolute",
    left: 0,
    right: 0,
    bottom: 0,
    padding: 24,
    gap: 14,
    backgroundColor: "#000000b3",
  },
  scanHint: { color: "#fffaf1", textAlign: "center", lineHeight: 21 },
});
