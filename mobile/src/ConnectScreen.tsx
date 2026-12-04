// "Connect to your Clearstream" (README "Connect the app to your server"): the first screen of a build with no preset
// server, and Servers → Add a server. Type the address or scan the code in Clearstream's Settings → Devices → Connect
// your phone; the app checks it's a Clearstream (src/servers.ts checkServer) before saving it.
import React, { useState } from "react";
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { CameraView, useCameraPermissions } from "expo-camera";
import Ionicons from "@expo/vector-icons/Ionicons";
import {
  checkServer,
  defaultName,
  normalizeAddress,
  PROBLEM_WORDS,
  scannedAddress,
  Server,
} from "./servers";

export const CONNECT_WORDS = {
  title: "Connect to your Clearstream",
  text: "Type the address you open Clearstream at, or scan the code in Clearstream’s Settings → Devices → Connect your phone.",
  placeholder: "https://clearstream.example.com",
  connect: "Connect",
  checking: "Checking…",
  scan: "Scan QR",
  scanHint:
    "Point the camera at the code in Clearstream’s Settings → Devices → Connect your phone.",
  cameraOff:
    "Clearstream needs the camera only to scan that code. Turn it on in Settings → Clearstream, or type the address.",
  notAnAddress: "That code isn’t a Clearstream address.",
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
  const connect = async (text: string) => {
    const origin = normalizeAddress(text);
    if (!origin) return setProblem(PROBLEM_WORDS.invalid);
    setBusy(true);
    setProblem(null);
    const result = await checkServer(origin, (url, init) => fetch(url, init));
    setBusy(false);
    if (!result.ok) return setProblem(PROBLEM_WORDS[result.problem]);
    onConnected({ name: defaultName(result.origin), origin: result.origin });
  };
  const scan = async () => {
    setProblem(null);
    const allowed = permission?.granted || (await requestPermission()).granted;
    if (allowed) setScanning(true);
    else setProblem(CONNECT_WORDS.cameraOff);
  };
  return (
    <SafeAreaView style={s.root}>
      <KeyboardAvoidingView
        style={s.body}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <Ionicons name="tv-outline" size={40} color="#71e7cf" />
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
          placeholderTextColor="#5d6270"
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
          {busy && <ActivityIndicator color="#09271f" />}
          <Text style={s.primaryText}>
            {busy ? CONNECT_WORDS.checking : CONNECT_WORDS.connect}
          </Text>
        </Pressable>
        <Pressable
          accessibilityRole="button"
          disabled={busy}
          onPress={scan}
          style={s.secondary}
        >
          <Ionicons name="qr-code-outline" size={20} color="#e9eef7" />
          <Text style={s.secondaryText}>{CONNECT_WORDS.scan}</Text>
        </Pressable>
        {onCancel && (
          <Pressable
            accessibilityRole="button"
            onPress={onCancel}
            style={s.cancel}
          >
            <Text style={s.cancelText}>Cancel</Text>
          </Pressable>
        )}
      </KeyboardAvoidingView>
      <Modal
        visible={scanning}
        animationType="slide"
        onRequestClose={() => setScanning(false)}
      >
        <View style={s.scanner}>
          <CameraView
            style={StyleSheet.absoluteFill}
            facing="back"
            barcodeScannerSettings={{ barcodeTypes: ["qr"] }}
            onBarcodeScanned={
              scanning
                ? ({ data }) => {
                    setScanning(false);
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
            <Pressable
              accessibilityRole="button"
              onPress={() => setScanning(false)}
              style={s.secondary}
            >
              <Text style={s.secondaryText}>Cancel</Text>
            </Pressable>
          </SafeAreaView>
        </View>
      </Modal>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#090909" },
  body: { flex: 1, justifyContent: "center", padding: 28, gap: 14 },
  title: { color: "#f4f6fa", fontSize: 26, fontWeight: "700" },
  text: { color: "#a9b0c1", fontSize: 15, lineHeight: 22 },
  input: {
    marginTop: 8,
    height: 50,
    borderRadius: 12,
    paddingHorizontal: 14,
    backgroundColor: "#191b20",
    color: "#f4f6fa",
    fontSize: 16,
    borderWidth: 1,
    borderColor: "#2a2e36",
  },
  problem: { color: "#ff9b8f", fontSize: 14, lineHeight: 20 },
  primary: {
    flexDirection: "row",
    gap: 10,
    justifyContent: "center",
    alignItems: "center",
    backgroundColor: "#71e7cf",
    height: 50,
    borderRadius: 25,
  },
  primaryText: { color: "#09271f", fontWeight: "700", fontSize: 16 },
  dim: { opacity: 0.5 },
  secondary: {
    flexDirection: "row",
    gap: 8,
    justifyContent: "center",
    alignItems: "center",
    height: 48,
    borderRadius: 24,
    borderWidth: 1,
    borderColor: "#2f343d",
  },
  secondaryText: { color: "#e9eef7", fontWeight: "600", fontSize: 15 },
  cancel: { alignItems: "center", padding: 10 },
  cancelText: { color: "#a9b0c1", fontWeight: "600" },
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
  scanHint: { color: "#e9eef7", textAlign: "center", lineHeight: 21 },
});
