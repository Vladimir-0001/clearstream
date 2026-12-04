import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  Image,
  BackHandler,
  Keyboard,
  KeyboardAvoidingView,
  Linking,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { SafeAreaProvider, SafeAreaView } from "react-native-safe-area-context";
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
  parseState,
  routeScript,
  trailerFrame,
  trustedPage,
  unreachable,
} from "./src/navigation";
import { bridgeScript } from "./src/bridge";
import {
  Cue,
  Film,
  mergeCues,
  parsePlayer,
  playerScript,
  Subs,
  ToPage,
} from "./src/player";
import { NativePlayer } from "./src/NativePlayer";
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

const TABS: {
  route: Route;
  title: string;
  icon: keyof typeof Ionicons.glyphMap;
}[] = [
  { route: "home", title: "Home", icon: "home-outline" },
  { route: "movies", title: "Browse", icon: "search-outline" },
  { route: "library", title: "Library", icon: "albums-outline" },
  { route: "watchlist", title: "My List", icon: "bookmark-outline" },
  { route: "downloads", title: "Downloads", icon: "download-outline" },
];
const INITIAL = {
  type: "state",
  route: "home",
  canBack: false,
  modal: false,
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
  const bridge = useMemo(() => bridgeScript(origin), [origin]);
  const currentUrl = useRef<string>(origin + "/");
  // The app's own player (src/player.ts): the film the page handed over, its subtitles and the cues on show.
  const [film, setFilm] = useState<Film | null>(null);
  const [subs, setSubs] = useState<Subs | null>(null);
  const [stop, setStop] = useState(0);
  const [cues, setCues] = useState<{
    id: string;
    cues: Cue[];
    shift: number;
  } | null>(null);
  const tell = (event: ToPage) => {
    if (event.type === "sub") {
      setSubs((was) => was && { ...was, on: event.id });
      setCues(null);
    }
    web.current?.injectJavaScript(playerScript(event, origin));
  };
  // The website's player is full-bleed; native header, tabs and status bar step aside for it.
  // A film in the app's player plays on even if the page behind it fails (iOS may end a web view's process while the
  // app is out of sight); the page's error shows once the player closes.
  const immersive = (page.player && !error) || !!film;
  // Films play in landscape, as in native streaming apps; rotation is free again after closing.
  const landscape = immersive && (page.landscape || !!film);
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
      edges={immersive ? [] : ["top", "bottom", "left", "right"]}
    >
      <StatusBar style="light" hidden={immersive} animated />
      {page.modal && !immersive && (
        <View style={s.header}>
          <Pressable
            accessibilityLabel="Go back"
            disabled={!canBack || error}
            onPress={goBack}
            style={s.headerButton}
          >
            <Ionicons
              name="chevron-back"
              size={25}
              color={canBack && !error ? "#e9eef7" : "#444857"}
            />
          </Pressable>
          <View style={s.brand}>
            <Image
              accessibilityRole="header"
              accessibilityLabel="Clearstream"
              source={require("./assets/wordmark.png")}
              style={s.wordmark}
              resizeMode="contain"
            />
          </View>
          <Pressable
            accessibilityLabel="Reload Clearstream"
            accessibilityState={{ disabled: !reloadEnabled }}
            disabled={!reloadEnabled}
            onPress={retry}
            style={s.headerButton}
          >
            <Ionicons
              name="refresh-outline"
              size={21}
              color={reloadEnabled ? "#a9b0c1" : "#444857"}
            />
          </Pressable>
        </View>
      )}
      {page.authenticated &&
        (page.route === "movies" || page.route === "series") &&
        !page.modal && (
          <View style={s.segment}>
            {(["movies", "series"] as const).map((r) => (
              <Pressable
                accessibilityRole="tab"
                accessibilityState={{ selected: page.route === r }}
                key={r}
                onPress={() => navigate(r)}
                style={[s.segmentButton, page.route === r && s.segmentActive]}
              >
                <Text style={s.segmentText}>
                  {r === "movies" ? "Movies" : "TV Shows"}
                </Text>
              </Pressable>
            ))}
          </View>
        )}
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
            const said = parsePlayer(nativeEvent.data, nativeEvent.url, origin);
            if (said?.type === "play") {
              const { type, ...handed } = said;
              setFilm((was) => {
                // A new film forgets the last one's subtitles; the same film started again keeps them.
                if (
                  !was ||
                  was.title !== handed.title ||
                  was.sub !== handed.sub
                ) {
                  setSubs(null);
                  setCues(null);
                }
                return handed;
              });
            } else if (said?.type === "subs")
              setSubs({ list: said.list, on: said.on });
            else if (said?.type === "meta") {
              // What the page learned after the hand-off (the title from /display, the next episode, the credits).
              const { type, ...learned } = said;
              setFilm((was) => was && { ...was, ...learned });
            } else if (said?.type === "cues")
              // A window of a track still being read joins what is held (src/player.ts mergeCues).
              setCues((was) => ({
                id: said.id,
                shift: said.shift,
                cues: mergeCues(
                  was?.id === said.id ? was.cues : [],
                  said.cues,
                  said.add,
                ),
              }));
            else if (said?.type === "stop")
              // The app's player saves, ends the session, says "stopped" and closes (NativePlayer).
              setStop((n) => (film ? n + 1 : n));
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
      {film && (
        <NativePlayer
          origin={origin}
          film={film}
          stop={stop}
          subs={subs}
          cues={cues && cues.id === subs?.on ? cues : null}
          tell={tell}
          onClose={() => {
            setFilm(null);
            setSubs(null);
            setCues(null);
            setStop(0); // the next film's player starts with no stop asked
          }}
        />
      )}
      {!keyboard && !immersive && (
        <View accessibilityRole="tablist" style={s.tabs}>
          {TABS.map((tab) => {
            const selected =
              page.route === tab.route ||
              (tab.route === "movies" && page.route === "series");
            const disabled =
              !page.authenticated || page.modal || loading || error;
            return (
              <Pressable
                key={tab.route}
                accessibilityRole="tab"
                accessibilityLabel={tab.title}
                accessibilityState={{ selected, disabled }}
                disabled={disabled}
                onPress={() => navigate(tab.route)}
                style={[s.tab, disabled && s.disabled]}
              >
                <View style={[s.tabIcon, selected && s.selected]}>
                  <Ionicons
                    name={tab.icon}
                    size={21}
                    color={selected ? "#e4f6ed" : "#858985"}
                  />
                </View>
                <Text
                  numberOfLines={1}
                  style={[s.tabLabel, selected && s.selectedText]}
                >
                  {tab.title}
                </Text>
              </Pressable>
            );
          })}
          {/* The saved servers: switch, add, remove. Only a server other than the first is named (stays usable
              while a page fails; like Reload, never over a dialog or the player). */}
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={badge ? `Servers, using ${badge}` : "Servers"}
            accessibilityHint="Switch, add or remove a server"
            accessibilityState={{ disabled: !reloadEnabled }}
            disabled={!reloadEnabled}
            onPress={() => {
              Keyboard.dismiss();
              onServers();
            }}
            style={[s.server, !reloadEnabled && s.disabled]}
          >
            <View style={s.tabIcon}>
              <Ionicons
                name="swap-horizontal-outline"
                size={18}
                color="#858985"
              />
            </View>
            {badge && (
              <Text numberOfLines={1} style={s.tabLabel}>
                {badge}
              </Text>
            )}
          </Pressable>
        </View>
      )}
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
const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#090909" },
  immersive: { backgroundColor: "#000" },
  header: {
    height: 52,
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 8,
    borderBottomWidth: 1,
    borderColor: "#222522",
  },
  headerButton: {
    width: 34,
    height: 48,
    alignItems: "center",
    justifyContent: "center",
  },
  brand: { flex: 1, alignItems: "center" },
  wordmark: { width: 137, height: 18 },
  content: { flex: 1 },
  web: { flex: 1, backgroundColor: "#0a0a0c" },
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
    backgroundColor: "#090909",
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
  tabs: {
    flexDirection: "row",
    paddingTop: 6,
    paddingBottom: 6,
    borderTopWidth: 1,
    borderColor: "#222522",
  },
  tab: { flex: 1, alignItems: "center", gap: 3, minHeight: 44 },
  server: { width: 48, alignItems: "center", gap: 3, minHeight: 44 },
  tabIcon: {
    borderRadius: 14,
    width: 34,
    height: 25,
    alignItems: "center",
    justifyContent: "center",
  },
  selected: { backgroundColor: "transparent" },
  tabLabel: { color: "#858985", fontSize: 10, fontWeight: "500" },
  selectedText: { color: "#e4f6ed" },
  disabled: { opacity: 0.45 },
  segment: {
    flexDirection: "row",
    padding: 8,
    gap: 8,
    justifyContent: "center",
  },
  segmentButton: {
    paddingVertical: 8,
    paddingHorizontal: 26,
    borderRadius: 18,
  },
  segmentActive: { backgroundColor: "#25313c" },
  segmentText: { color: "#e9eef7", fontWeight: "600" },
});
