import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  BackHandler,
  Keyboard,
  KeyboardAvoidingView,
  Linking,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  useWindowDimensions,
  View,
} from "react-native";
import {
  SafeAreaProvider,
  SafeAreaView,
  useSafeAreaInsets,
} from "react-native-safe-area-context";
import { StatusBar } from "expo-status-bar";
import * as ScreenOrientation from "expo-screen-orientation";
import { File, Paths } from "expo-file-system";
import { setAudioModeAsync } from "expo-audio";
import * as SplashScreen from "expo-splash-screen";
import Ionicons from "@expo/vector-icons/Ionicons";
import { WebView } from "react-native-webview";
import {
  backScript,
  canReload,
  PageState,
  Route,
  navigationPolicy,
  parseServersAsk,
  parseState,
  routeScript,
  trailerFrame,
  trustedPage,
  unreachable,
} from "./src/navigation";
import { bridgeScript } from "./src/bridge";
import { ServersPill, TabBar } from "./src/TabBar";
import { dockVisible, serversLabel, serversPillVisible } from "./src/tabs";
import { AUDIO_MODE, splashDone } from "./src/media";
import {
  addServer,
  currentServer,
  loadServers,
  parsePresets,
  removeServer,
  saveServers,
  Server,
  serverBadge,
  ServerList,
  TextStore,
} from "./src/servers";
import { ConnectScreen } from "./src/ConnectScreen";
import { ServersSheet } from "./src/ServersSheet";

// Picture in Picture and sound out of sight (src/media.ts). A failure only loses those; the app still plays.
SplashScreen.preventAutoHideAsync().catch(() => {});
setAudioModeAsync(AUDIO_MODE).catch(() => {});

// Read synchronously at launch, so the first page already comes from the saved server. The saved servers live in
// clearstream-servers.json; clearstream-server.txt is the old "main"/"beta" choice, read once (src/servers.ts).
const fileStore = (name: string): TextStore => ({
  read: () => {
    const file = new File(Paths.document, name);
    return file.exists ? file.textSync() : null;
  },
  write: (value) => {
    const file = new File(Paths.document, name);
    if (!file.exists) file.create();
    file.writeSync(value);
  },
});
const listStore = fileStore("clearstream-servers.json");
const legacyStore = fileStore("clearstream-server.txt");
// The build's own servers, if any (README "Connect the app to your server"): never in Git.
const PRESETS = parsePresets(process.env.EXPO_PUBLIC_DEFAULT_SERVERS);

const INITIAL = {
  type: "state",
  route: "home",
  canBack: false,
  modal: false,
  menu: false,
  signIn: false,
  player: false,
  landscape: false,
  authenticated: false,
} as PageState;
function Shell({
  server,
  other,
  badge,
  onSwitch,
  onServers,
}: {
  server: Server;
  other: Server | null;
  badge: string | null;
  onSwitch: (next: Server) => void;
  onServers: () => void;
}) {
  const web = useRef<WebView<{}>>(null);
  const [page, setPage] = useState(INITIAL);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [keyboard, setKeyboard] = useState(false);
  const [documentBack, setDocumentBack] = useState(false);
  const origin = server.origin;
  const { bottom } = useSafeAreaInsets();
  const { width } = useWindowDimensions();
  // The page runs to the bottom edge, under the floating dock; the bridge tells it the phone's home-indicator inset.
  const bridge = useMemo(
    () => bridgeScript(origin, bottom, badge),
    [origin, bottom, badge],
  );
  useEffect(() => {
    web.current?.injectJavaScript(
      `window.__clearView?.inset(${Number(bottom) || 0});true;`,
    );
  }, [bottom]);
  // The account menu's Servers label follows the saved servers (a badge added or removed) without reloading the page.
  useEffect(() => {
    web.current?.injectJavaScript(
      `window.__clearView?.servers(${JSON.stringify(serversLabel(badge))});true;`,
    );
  }, [badge]);
  const currentUrl = useRef<string>(origin + "/");
  // The website's player is full-bleed; native header, tabs and status bar step aside for it.
  // There is no native player (docs/IPHONE-APP.md "The player"): the site's own player plays every film, so the only
  // controls on screen are the site's, never iOS's.
  const immersive = page.player && !error;
  // Films play in landscape, as in native streaming apps; rotation is free again after closing.
  const landscape = immersive && page.landscape;
  useEffect(() => {
    const change = landscape
      ? ScreenOrientation.lockAsync(ScreenOrientation.OrientationLock.LANDSCAPE)
      : ScreenOrientation.unlockAsync();
    change.catch(() => {});
  }, [landscape]);
  const canBack =
    page.canBack || (!trustedPage(currentUrl.current, origin) && documentBack);
  const goBack = () => {
    if (trustedPage(currentUrl.current, origin) && page.canBack)
      web.current?.injectJavaScript(backScript(origin));
    else if (documentBack) web.current?.goBack();
  };
  useEffect(() => {
    const sub = BackHandler.addEventListener("hardwareBackPress", () => {
      if (!canBack) return false;
      goBack();
      return true;
    });
    return () => sub.remove();
  }, [canBack, page.canBack, documentBack]);
  useEffect(() => {
    const show = Keyboard.addListener("keyboardDidShow", () =>
      setKeyboard(true),
    );
    const hide = Keyboard.addListener("keyboardDidHide", () =>
      setKeyboard(false),
    );
    return () => {
      show.remove();
      hide.remove();
    };
  }, []);
  useEffect(() => {
    if (!loading) return;
    const timer = setTimeout(() => {
      setError(true);
      setLoading(false);
    }, 25000);
    return () => clearTimeout(timer);
  }, [loading]);
  useEffect(() => {
    if (splashDone(loading, error)) SplashScreen.hideAsync().catch(() => {});
  }, [loading, error]);
  const reloadEnabled = canReload(page.modal, error);
  const retry = () => {
    if (!reloadEnabled) return;
    setError(false);
    setLoading(true);
    web.current?.reload();
  };
  const down = unreachable(server, other);
  const external = (url: string) => {
    if (navigationPolicy(url, origin) !== "external") return;
    Alert.alert("Open in browser?", new URL(url).hostname, [
      { text: "Cancel", style: "cancel" },
      {
        text: "Open",
        onPress: () => {
          void Linking.openURL(url).catch(() =>
            Alert.alert("Could not open link", "Try again from the website."),
          );
        },
      },
    ]);
  };
  const navigate = (route: Route) => {
    Keyboard.dismiss();
    web.current?.injectJavaScript(routeScript(route, origin));
  };
  return (
    <SafeAreaView
      style={[s.root, immersive && s.immersive]}
      edges={immersive ? [] : ["top", "left", "right"]}
    >
      <StatusBar style="light" hidden={immersive} animated />
      <KeyboardAvoidingView
        style={s.content}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <WebView<{}>
          ref={web}
          style={s.web}
          source={{ uri: origin + "/#/home" }}
          originWhitelist={["*"]}
          onShouldStartLoadWithRequest={(request) => {
            const policy = navigationPolicy(request.url, origin);
            if (policy === "internal") return true;
            // iOS asks for frames too: the site's trailer player plays in the page.
            if (request.isTopFrame === false && trailerFrame(request.url))
              return true;
            if (
              request.isTopFrame !== false &&
              policy === "external" &&
              request.navigationType === "click"
            )
              external(request.url);
            return false;
          }}
          onOpenWindow={({ nativeEvent }) => external(nativeEvent.targetUrl)}
          injectedJavaScript={bridge}
          injectedJavaScriptForMainFrameOnly
          onMessage={({ nativeEvent }) => {
            const next = parseState(nativeEvent.data, nativeEvent.url, origin);
            if (next) return setPage(next);
            if (parseServersAsk(nativeEvent.data, nativeEvent.url, origin))
              return onServers();
          }}
          onNavigationStateChange={(state) => {
            currentUrl.current = state.url;
            setDocumentBack(state.canGoBack);
          }}
          onLoadStart={() => {
            setLoading(true);
            setError(false);
          }}
          onLoadEnd={() => setLoading(false)}
          onError={() => {
            setLoading(false);
            setError(true);
          }}
          onHttpError={({ nativeEvent }) => {
            if (
              nativeEvent.statusCode >= 400 &&
              trustedPage(nativeEvent.url, origin)
            ) {
              setLoading(false);
              setError(true);
            }
          }}
          onContentProcessDidTerminate={() => {
            setLoading(false);
            setError(true);
          }}
          onRenderProcessGone={() => {
            setLoading(false);
            setError(true);
          }}
          allowsInlineMediaPlayback
          allowsAirPlayForMediaPlayback
          allowsPictureInPictureMediaPlayback
          allowsFullscreenVideo
          mediaPlaybackRequiresUserAction={false}
          sharedCookiesEnabled
          thirdPartyCookiesEnabled={false}
          javaScriptCanOpenWindowsAutomatically={false}
          allowsBackForwardNavigationGestures={!page.modal}
          // No rubber band: a drag past the top or bottom must never move the page's fixed header or reveal the
          // backdrop behind it (docs/IPHONE-APP.md "Overscroll"). pullToRefresh would force the bounce back on.
          bounces={false}
          overScrollMode="never"
          contentInsetAdjustmentBehavior="never"
          automaticallyAdjustContentInsets={false}
          setSupportMultipleWindows
        />
        {loading && !error && (
          <View style={s.loading} pointerEvents="none">
            <ActivityIndicator color="#71e7cf" />
            <Text style={s.loadingText}>Loading…</Text>
          </View>
        )}
        {error && (
          <View style={s.error}>
            <Ionicons name="cloud-offline-outline" size={44} color="#71e7cf" />
            <Text style={s.errorTitle}>{down.title}</Text>
            {down.text && <Text style={s.errorText}>{down.text}</Text>}
            <Pressable
              accessibilityRole="button"
              onPress={retry}
              style={s.retry}
            >
              <Text style={s.retryText}>{down.action}</Text>
            </Pressable>
            <Pressable
              accessibilityRole="button"
              onPress={onServers}
              style={s.secondary}
            >
              <Text style={s.secondaryText}>Servers</Text>
            </Pressable>
            {down.switchTo && (
              <Pressable
                accessibilityRole="button"
                onPress={() => down.switchTo && onSwitch(down.switchTo)}
                style={s.secondary}
              >
                <Text style={s.secondaryText}>Open {down.switchTo.name}</Text>
              </Pressable>
            )}
          </View>
        )}
      </KeyboardAvoidingView>
      <TabBar
        route={page.route}
        visible={dockVisible(page, { keyboard, immersive, error }, width)}
        bottomInset={bottom}
        onSelect={navigate}
      />
      <ServersPill
        visible={serversPillVisible(page, {
          keyboard,
          immersive,
          error,
          loading,
        })}
        bottomInset={bottom}
        label={serversLabel(badge)}
        onPress={onServers}
      />
    </SafeAreaView>
  );
}
// The saved servers and which one is open. No server (a build without presets, or every server removed): the
// Connect screen. The Shell is keyed by server, so a switch drops the other server's page, history and bridge before
// the new one loads.
function Root() {
  const [list, setList] = useState<ServerList>(() =>
    loadServers(listStore, PRESETS, legacyStore),
  );
  const [adding, setAdding] = useState(false);
  const [sheet, setSheet] = useState(false);
  const change = (next: ServerList) => {
    saveServers(listStore, next);
    setList(next);
  };
  const server = currentServer(list);
  useEffect(() => {
    if (!server) SplashScreen.hideAsync().catch(() => {});
  }, [server]);
  if (!server || adding)
    return (
      <ConnectScreen
        onConnected={(added) => {
          setAdding(false);
          change(addServer(list, added));
        }}
        onCancel={server ? () => setAdding(false) : undefined}
      />
    );
  const other = list.servers.find((x) => x.origin !== server.origin) ?? null;
  return (
    <>
      <Shell
        key={server.origin}
        server={server}
        other={other}
        badge={serverBadge(list)}
        onSwitch={(next) => change({ ...list, current: next.origin })}
        onServers={() => setSheet(true)}
      />
      <ServersSheet
        visible={sheet}
        list={list}
        onSelect={(origin) => {
          setSheet(false);
          if (origin !== list.current) change({ ...list, current: origin });
        }}
        onRemove={(origin) => change(removeServer(list, origin))}
        onAdd={() => {
          setSheet(false);
          setAdding(true);
        }}
        onClose={() => setSheet(false)}
      />
    </>
  );
}
export default function App() {
  return (
    <SafeAreaProvider>
      <Root />
    </SafeAreaProvider>
  );
}
// The site's own page colour (base.css --bg), under the status bar, behind the page and on the error screen.
const BG = "#0a0a0c";
const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: BG },
  immersive: { backgroundColor: "#000" },
  content: { flex: 1 },
  web: { flex: 1, backgroundColor: BG },
  loading: {
    position: "absolute",
    top: 0,
    left: 0,
    right: 0,
    padding: 12,
    flexDirection: "row",
    gap: 10,
    justifyContent: "center",
    backgroundColor: "#151b27",
  },
  loadingText: { color: "#c3cbd9", fontSize: 13 },
  error: {
    ...StyleSheet.absoluteFill,
    backgroundColor: BG,
    alignItems: "center",
    justifyContent: "center",
    padding: 32,
    gap: 18,
  },
  errorTitle: { color: "#f4f6fa", fontSize: 23, fontWeight: "600" },
  errorText: { color: "#a9b0c1", textAlign: "center", lineHeight: 24 },
  retry: {
    backgroundColor: "#71e7cf",
    paddingVertical: 14,
    paddingHorizontal: 26,
    borderRadius: 24,
  },
  retryText: { color: "#09271f", fontWeight: "700" },
  secondary: { paddingVertical: 12, paddingHorizontal: 22 },
  secondaryText: { color: "#a9b0c1", fontWeight: "600" },
});
