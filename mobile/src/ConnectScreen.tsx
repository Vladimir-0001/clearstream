// "Connect to your Clearstream" (README "Connect the app to your server"): the first screen of a build with no preset
// server, and Servers → Add a server. Type the address or scan the code in Clearstream's Settings → Devices → Connect
// your phone; the app checks it's a Clearstream (src/servers.ts checkServer) before saving it.
import { palette } from "./palette";
import React, { useState } from "react";
import {
  ActivityIndicator,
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
        style={s.root}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <ScrollView
          contentContainerStyle={s.body}
          keyboardShouldPersistTaps="handled"
        >
          <View style={s.emblem}>
            <Ionicons name="tv-outline" size={30} color={palette.accent} />
          </View>
          <Text accessibilityRole="header" style={s.title}>
            {CONNECT_WORDS.title}
          </Text>
          <Text style={s.text}>{CONNECT_WORDS.text}</Text>
          <Text style={s.fieldLabel}>Server address</Text>
          <TextInput
            accessibilityLabel="Server address"
            value={address}
            onChangeText={(t) => {
              setAddress(t);
              setProblem(null);
            }}
            onSubmitEditing={() => connect(address)}
            placeholder={CONNECT_WORDS.placeholder}
            placeholderTextColor={palette.caption}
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
            {busy && <ActivityIndicator color={palette.onAccent} />}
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
            <Ionicons name="qr-code-outline" size={20} color={palette.text} />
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
        </ScrollView>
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
  root: { flex: 1, backgroundColor: palette.canvas },
  body: {
    flexGrow: 1,
    justifyContent: "center",
    padding: 24,
    gap: 14,
    width: "100%",
    maxWidth: 480,
    alignSelf: "center",
  },
  emblem: {
    alignSelf: "flex-start",
    padding: 14,
    backgroundColor: palette.raised,
    borderRadius: 18,
  },
  fieldLabel: {
    color: palette.secondary,
    fontWeight: "600",
    marginTop: 12,
    marginBottom: -6,
  },
  title: {
    color: palette.text,
    fontSize: 28,
    fontWeight: "700",
    letterSpacing: -0.7,
  },
  text: { color: palette.secondary, fontSize: 15, lineHeight: 22 },
  input: {
    minHeight: 50,
    paddingVertical: 10,
    borderRadius: 12,
    paddingHorizontal: 14,
    backgroundColor: palette.raised,
    color: palette.text,
    fontSize: 16,
    borderWidth: 1,
    borderColor: palette.line,
  },
  problem: { color: "#ff9b8f", fontSize: 14, lineHeight: 20 },
  primary: {
    flexDirection: "row",
    gap: 10,
    justifyContent: "center",
    alignItems: "center",
    backgroundColor: palette.accent,
    minHeight: 50,
    paddingVertical: 12,
    borderRadius: 12,
  },
  primaryText: { color: palette.onAccent, fontWeight: "700", fontSize: 16 },
  dim: { opacity: 0.5 },
  secondary: {
    flexDirection: "row",
    gap: 8,
    justifyContent: "center",
    alignItems: "center",
    minHeight: 50,
    paddingVertical: 12,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: palette.line,
  },
  secondaryText: { color: palette.text, fontWeight: "600", fontSize: 15 },
  cancel: { alignItems: "center", minHeight: 44, justifyContent: "center" },
  cancelText: { color: palette.secondary, fontWeight: "600" },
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
  scanHint: { color: palette.text, textAlign: "center", lineHeight: 21 },
});
