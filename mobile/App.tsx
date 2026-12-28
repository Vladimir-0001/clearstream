import { LaunchSignal, WaitingMark, nativeLaunch } from "./src/LaunchSignal";
import { GlassAction } from "./src/Glass";
import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  AppState,
  BackHandler,
  Keyboard,
  KeyboardAvoidingView,
  Linking,
  Modal,
  Platform,
  Pressable,
  ScrollView,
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
  canWatchdogPing,
  decideAppStateChange,
  nextLastTrustedUrl,
  nextLastTrustedUrlFromNav,
  normalizeAppState,
  PageState,
  parsePong,
  parseServersAsk,
  parseState,
  PING_WATCHDOG_MS,
  pingScript,
  recordRecoveryAttempt,
  recoveryUrl,
  resumeScript,
  Route,
  routeScript,
  ShellAppState,
  suspendScript,
  navigationPolicy,
  trailerFrame,
  trustedPage,
  unreachable,
} from "./src/navigation";
import { bridgeScript } from "./src/bridge";
import { dockSides, pageWidth } from "./src/tabs";
import { ServersPill, TabBar } from "./src/TabBar";
import {
  dockVisible,
  pillRoom,
  pillRoomKept,
  serversLabel,
  serversPillVisible,
} from "./src/tabs";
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
import { AGENT, appCheck, SAVED_PROBLEMS, STORE } from "./src/store";
import { ASK_AGAIN, PAGE_AGAIN, useComeback } from "./src/comeback";
import { StoreGate } from "./src/StoreGate";
import { Welcome } from "./src/Welcome";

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
// Day 34: the glass top bar runs under the status bar. Default off: a build sets EXPO_PUBLIC_GLASS_TOPBAR=1 to try it (not
// yet seen on a phone; docs/IPHONE-APP.md "Glass top bar"). Off (and on iPad or in landscape), the shell pads the top with a native band, as before.
const GLASS_TOPBAR = process.env.EXPO_PUBLIC_GLASS_TOPBAR === "1";
// The web draws the glass bar on a portrait phone only (width <= 767, taller than wide); iPad and landscape keep the native band.
const glassBar = (width: number, height: number) =>
  GLASS_TOPBAR && width < 768 && height > width;
const PRESETS = STORE
  ? []
  : parsePresets(process.env.EXPO_PUBLIC_DEFAULT_SERVERS);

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
  launching,
  dismissLaunch,
}: {
  server: Server;
  other: Server | null;
  badge: string | null;
  onSwitch: (next: Server) => void;
  onServers: () => void;
  launching: boolean;
  dismissLaunch: () => void;
}) {
  const web = useRef<WebView<{}>>(null);
  const [page, setPage] = useState(INITIAL);
  const [loading, setLoading] = useState(true);
  const [slow, setSlow] = useState(false);
  const [error, setError] = useState(false);
  const [keyboard, setKeyboard] = useState(false);
  const [documentBack, setDocumentBack] = useState(false);
  const origin = server.origin;
  const [sourceUri, setSourceUri] = useState<string>(origin + "/#/home");
  const webSource = useMemo(() => ({ uri: sourceUri }), [sourceUri]);
  const [webKey, setWebKey] = useState(0);
  const { bottom, top, left, right } = useSafeAreaInsets();
  const { width, height } = useWindowDimensions();
  const glass = glassBar(width, height);
  const glassTop = glass ? top : 0;
  // The page runs to the bottom edge, under the floating dock; the bridge tells it the phone's home-indicator inset.
  const bridge = useMemo(
    () => bridgeScript(origin, bottom, badge, glassTop),
    [origin, bottom, badge, glassTop],
  );
  useEffect(() => {
    web.current?.injectJavaScript(
      `window.__clearView?.inset(${Number(bottom) || 0});true;`,
    );
  }, [bottom]);
  useEffect(() => {
    web.current?.injectJavaScript(
      `window.__clearView?.top(${Number(glassTop) || 0});true;`,
    );
  }, [glassTop]);
  // The account menu's Servers label follows the saved servers (a badge added or removed) without reloading the page.
  useEffect(() => {
    web.current?.injectJavaScript(
      `window.__clearView?.servers(${JSON.stringify(serversLabel(badge))});true;`,
    );
  }, [badge]);
  const currentUrl = useRef<string>(origin + "/#/home");
  const lastTrustedUrl = useRef<string>(origin + "/#/home");
  const appState = useRef<ShellAppState>(
    normalizeAppState(AppState.currentState),
  );
  const wasBackgrounded = useRef(appState.current === "background");
  const pendingRecover = useRef(false);
  const recoveryAttempts = useRef<number[]>([]);
  const errorAutoRetried = useRef(false);
  const loadingRef = useRef(loading);
  loadingRef.current = loading;
  const errorRef = useRef(error);
  errorRef.current = error;
  const authenticatedRef = useRef(page.authenticated);
  authenticatedRef.current = page.authenticated;
  const signInRef = useRef(page.signIn);
  signInRef.current = page.signIn;
  const pingSeq = useRef(0);
  const pendingPingId = useRef<string | null>(null);
  const pingTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const resetPageState = () => {
    authenticatedRef.current = false;
    signInRef.current = false;
    setPage(INITIAL);
  };
  const clearPingWatchdog = () => {
    if (pingTimer.current) {
      clearTimeout(pingTimer.current);
      pingTimer.current = null;
    }
    pendingPingId.current = null;
  };
  const reloadAtLastUrl = () => {
    clearPingWatchdog();
    const target = recoveryUrl(lastTrustedUrl.current, origin);
    currentUrl.current = target;
    loadingRef.current = true;
    errorRef.current = false;
    resetPageState();
    setDocumentBack(false);
    setError(false);
    setLoading(true);
    setSourceUri(target);
    setWebKey((k) => k + 1);
    setAudioModeAsync(AUDIO_MODE).catch(() => {});
  };
  const recoverWebView = () => {
    clearPingWatchdog();
    pendingRecover.current = false;
    const decision = recordRecoveryAttempt(
      recoveryAttempts.current,
      Date.now(),
    );
    recoveryAttempts.current = decision.next;
    if (!decision.allow) {
      errorAutoRetried.current = true;
      loadingRef.current = false;
      errorRef.current = true;
      resetPageState();
      setLoading(false);
      setError(true);
      return;
    }
    reloadAtLastUrl();
  };
  const startPingWatchdog = () => {
    clearPingWatchdog();
    if (!web.current || !canWatchdogPing(currentUrl.current, origin)) return;
    const id = `p${++pingSeq.current}`;
    pendingPingId.current = id;
    web.current.injectJavaScript(pingScript(origin, id));
    pingTimer.current = setTimeout(() => {
      if (pendingPingId.current !== id) return;
      pendingPingId.current = null;
      pingTimer.current = null;
      if (
        appState.current !== "active" ||
        loadingRef.current ||
        errorRef.current
      )
        return;
      recoverWebView();
    }, PING_WATCHDOG_MS);
  };
  const handleProcessTerminated = () => {
    clearPingWatchdog();
    resetPageState();
    if (appState.current !== "active") {
      pendingRecover.current = true;
      loadingRef.current = false;
      setLoading(false);
      return;
    }
    recoverWebView();
  };

  // The website's player is full-bleed; native header, tabs and status bar step aside for it.
  // There is no native player (docs/IPHONE-APP.md "The player"): the site's own player plays every film, so the only
  // controls on screen are the site's, never iOS's.
  const immersive = page.player && !error;
  const pillShown = serversPillVisible(page, {
    keyboard,
    immersive,
    error,
    loading,
  });
  const pillRoomShown = pillRoomKept(page, { immersive, error, loading });
  // Films play in landscape, as in native streaming apps; rotation is free again after closing or unmount.
  const landscape = immersive && page.landscape;
  useEffect(() => {
    const change = landscape
      ? ScreenOrientation.lockAsync(ScreenOrientation.OrientationLock.LANDSCAPE)
      : ScreenOrientation.unlockAsync();
    change.catch(() => {});
  }, [landscape]);
  useEffect(() => {
    return () => {
      ScreenOrientation.unlockAsync().catch(() => {});
    };
  }, []);
  useEffect(() => {
    const sub = AppState.addEventListener("change", (rawNext) => {
      const prev = appState.current;
      const next = normalizeAppState(rawNext);
      appState.current = next;
      const decision = decideAppStateChange(prev, next, {
        pendingRecover: pendingRecover.current,
        error: errorRef.current,
        errorAutoRetried: errorAutoRetried.current,
        loading: loadingRef.current,
        wasBackgrounded: wasBackgrounded.current,
      });
      if (next === "background") wasBackgrounded.current = true;
      else if (next === "active") wasBackgrounded.current = false;
      if (decision.action === "suspend") {
        clearPingWatchdog();
        if (decision.resetErrorRetry) errorAutoRetried.current = false;
        if (!errorRef.current) {
          web.current?.injectJavaScript(suspendScript(origin));
        }
        return;
      }
      if (decision.action === "none") {
        if (decision.resetErrorRetry) errorAutoRetried.current = false;
        return;
      }
      // Returning to active: re-apply AVAudioSession mode so phone calls/Siri/lock never leave playback silent.
      setAudioModeAsync(AUDIO_MODE).catch(() => {});
      if (decision.recoverPending) {
        recoverWebView();
        return;
      }
      if (decision.retryError) {
        errorAutoRetried.current = true;
        reloadAtLastUrl();
        return;
      }
      if (decision.notifyWeb) {
        web.current?.injectJavaScript(resumeScript(origin));
      }
      if (decision.startWatchdog) {
        startPingWatchdog();
      }
    });
    return () => {
      sub.remove();
      clearPingWatchdog();
    };
  }, [origin]);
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
    setSlow(false);
    if (!loading) return;
    // Give a slow first page a way out without aborting the load or starting a second one.
    const reveal = setTimeout(() => setSlow(true), 2000);
    const timer = setTimeout(() => {
      if (!loadingRef.current) return;
      loadingRef.current = false;
      errorRef.current = true;
      setError(true);
      setLoading(false);
    }, 25000);
    return () => {
      clearTimeout(reveal);
      clearTimeout(timer);
    };
  }, [loading, webKey]);
  useEffect(() => {
    // A fast WebView may finish before the local icon has drawn. Leave the
    // first handoff to the native animation, with the usual slow/error fallback.
    if ((!launching || error || slow) && splashDone(loading, error, slow))
      SplashScreen.hideAsync().catch(() => {});
  }, [loading, error, slow, launching]);
  useEffect(() => {
    if (slow || error || immersive || keyboard || page.modal) dismissLaunch();
  }, [slow, error, immersive, keyboard, page.modal, dismissLaunch]);
  const reloadEnabled = canReload(page.modal, error);
  const retry = () => {
    if (!reloadEnabled) return;
    pendingRecover.current = false;
    errorAutoRetried.current = false;
    recoveryAttempts.current = [];
    cameBack.current = 0;
    reloadAtLastUrl();
  };
  // The page couldn't open: ask the server quietly, and open the page when it answers. A server that answers while its
  // page still fails gets one try a minute (PAGE_AGAIN), until it has been away again.
  const cameBack = useRef(0);
  useComeback(
    error ? ASK_AGAIN.unreachable : null,
    async (request) => {
      const found = await appCheck(origin, fetch, undefined, request);
      if (!found.ok) cameBack.current = 0;
      return found.ok && Date.now() - cameBack.current >= PAGE_AGAIN;
    },
    () => {
      cameBack.current = Date.now();
      reloadAtLastUrl();
    },
  );
  const down = unreachable(server, other);
  const downText = STORE ? SAVED_PROBLEMS.unreachable : down.text;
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
      edges={
        immersive ? [] : glass ? ["left", "right"] : ["top", "left", "right"]
      }
    >
      <StatusBar style="light" hidden={immersive} animated />
      <KeyboardAvoidingView
        style={s.content}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <WebView<{}>
          key={webKey}
          ref={web}
          style={s.web}
          source={webSource}
          originWhitelist={["*"]}
          applicationNameForUserAgent={STORE ? AGENT : undefined}
          onShouldStartLoadWithRequest={(request) => {
            const policy = navigationPolicy(request.url, origin);
            if (policy === "internal") return true;
            // iOS asks for frames too: the site's trailer player plays in the page.
            if (
              !STORE &&
              request.isTopFrame === false &&
              trailerFrame(request.url)
            )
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
          injectedJavaScriptBeforeContentLoaded={nativeLaunch(origin)}
          injectedJavaScriptBeforeContentLoadedForMainFrameOnly
          injectedJavaScript={bridge}
          injectedJavaScriptForMainFrameOnly
          onMessage={({ nativeEvent }) => {
            const pong = parsePong(nativeEvent.data, nativeEvent.url, origin);
            if (pong && pong === pendingPingId.current) {
              clearPingWatchdog();
              return;
            }
            const next = parseState(nativeEvent.data, nativeEvent.url, origin);
            if (next) {
              // The trusted document can be interactive before its last resource finishes.
              if (loadingRef.current && (next.authenticated || next.signIn)) {
                loadingRef.current = false;
                setLoading(false);
              }
              authenticatedRef.current = next.authenticated;
              signInRef.current = next.signIn;
              lastTrustedUrl.current = nextLastTrustedUrl(
                lastTrustedUrl.current,
                next,
                origin,
              );
              return setPage(next);
            }
            if (parseServersAsk(nativeEvent.data, nativeEvent.url, origin))
              return onServers();
          }}
          onNavigationStateChange={(state) => {
            currentUrl.current = state.url;
            lastTrustedUrl.current = nextLastTrustedUrlFromNav(
              lastTrustedUrl.current,
              state.url,
              {
                authenticated: authenticatedRef.current,
                signIn: signInRef.current,
              },
              origin,
            );
            setDocumentBack(state.canGoBack);
          }}
          onLoadStart={({ nativeEvent }) => {
            if (!STORE && nativeEvent?.url && trailerFrame(nativeEvent.url))
              return;
            clearPingWatchdog();
            loadingRef.current = true;
            errorRef.current = false;
            resetPageState();
            setLoading(true);
            setError(false);
          }}
          onLoadEnd={() => {
            loadingRef.current = false;
            setLoading(false);
            if (!errorRef.current) errorAutoRetried.current = false;
          }}
          onError={() => {
            clearPingWatchdog();
            loadingRef.current = false;
            errorRef.current = true;
            resetPageState();
            setLoading(false);
            setError(true);
          }}
          onHttpError={({ nativeEvent }) => {
            if (
              nativeEvent.statusCode >= 400 &&
              trustedPage(nativeEvent.url, origin)
            ) {
              clearPingWatchdog();
              loadingRef.current = false;
              errorRef.current = true;
              resetPageState();
              setLoading(false);
              setError(true);
            }
          }}
          onContentProcessDidTerminate={handleProcessTerminated}
          onRenderProcessGone={handleProcessTerminated}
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
          <View style={s.loading}>
            <WaitingMark />
            {slow && (
              <>
                <ActivityIndicator color="#fffaf1" />
                <Text style={s.loadingText} accessibilityRole="header">
                  {`Connecting to ${server.name}…`}
                </Text>
                <GlassAction accessibilityRole="button" onPress={onServers}>
                  <Text style={s.secondaryText}>Servers</Text>
                </GlassAction>
              </>
            )}
          </View>
        )}
        {error && (
          <ScrollView style={s.error} contentContainerStyle={s.errorContent}>
            <Ionicons name="cloud-offline-outline" size={44} color="#71e7cf" />
            <Text style={s.errorTitle}>{down.title}</Text>
            <Text style={s.errorText}>{downText}</Text>
            <Pressable
              accessibilityRole="button"
              onPress={retry}
              style={s.retry}
            >
              <Text style={s.retryText}>{down.action}</Text>
            </Pressable>
            <GlassAction
              accessibilityRole="button"
              onPress={onServers}
              >
              <Text style={s.secondaryText}>Servers</Text>
            </GlassAction>
            {down.switchTo && (
              <GlassAction
                accessibilityRole="button"
                onPress={() => down.switchTo && onSwitch(down.switchTo)}
              >
                <Text style={s.secondaryText}>Open {down.switchTo.name}</Text>
              </GlassAction>
            )}
          </ScrollView>
        )}
      </KeyboardAvoidingView>
      {/* The page ends above the Servers pill (src/tabs.ts pillRoom), so the pill never sits on its controls; the room
          stays while the keyboard is up (pillRoomKept), so the page doesn't jump. */}
      <View style={{ height: pillRoom(pillRoomShown, bottom) }} />
      <TabBar
        route={page.route}
        visible={dockVisible(
          page,
          { keyboard, immersive, error },
          pageWidth(width, { left, right }, immersive),
        )}
        bottomInset={bottom}
        sides={dockSides({ left, right }, immersive)}
        onSelect={navigate}
      />
      <ServersPill
        visible={pillShown}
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
  const [sheet, setSheet] = useState<"closed" | "list" | "add">("closed");
  const closeSheet = () => setSheet("closed");
  const connected = (added: Server) => {
    closeSheet();
    change(addServer(list, added));
  };
  const change = (next: ServerList) => {
    saveServers(listStore, next);
    setList(next);
  };
  const server = currentServer(list);
  // Shell remounts on a server change. Only Root knows this is a fresh launch.
  const [launch, setLaunch] = useState(() => !!server && Platform.OS === "ios");
  const dismissLaunch = React.useCallback(() => setLaunch(false), []);
  const { top } = useSafeAreaInsets();
  const { width, height } = useWindowDimensions();
  // Shell's loading view starts below the top band, so its waiting mark sits half the band below centre.
  const settle = glassBar(width, height) ? 0 : top / 2;
  useEffect(() => {
    if (!server) SplashScreen.hideAsync().catch(() => {});
  }, [server]);
  if (!server)
    return STORE ? (
      <Welcome onConnected={connected} />
    ) : (
      <ConnectScreen onConnected={connected} />
    );
  const showServers = () => {
    dismissLaunch();
    setSheet("list");
  };
  const other = list.servers.find((x) => x.origin !== server.origin) ?? null;
  return (
    <View style={s.root} onTouchStart={launch ? dismissLaunch : undefined}>
      <StoreGate server={server} onServers={showServers} onStop={dismissLaunch}>
        <Shell
          launching={launch}
          dismissLaunch={dismissLaunch}
          key={server.origin}
          server={server}
          other={other}
          badge={serverBadge(list)}
          onSwitch={(next) => change({ ...list, current: next.origin })}
          onServers={showServers}
        />
      </StoreGate>
      {launch && sheet === "closed" && (
        <LaunchSignal done={dismissLaunch} settle={settle} />
      )}
      {/* Keep this WebView alive until a different server is actually chosen. */}
      <Modal
        visible={sheet !== "closed"}
        animationType="slide"
        presentationStyle="pageSheet"
        onRequestClose={closeSheet}
      >
        {sheet === "add" ? (
          <ConnectScreen onConnected={connected} onCancel={closeSheet} />
        ) : (
          <ServersSheet
            list={list}
            onSelect={(origin) => {
              closeSheet();
              if (origin !== list.current) change({ ...list, current: origin });
            }}
            onRemove={(origin) => {
              const next = removeServer(list, origin);
              if (!next.current) closeSheet();
              change(next);
            }}
            onAdd={() => setSheet("add")}
            onClose={closeSheet}
          />
        )}
      </Modal>
    </View>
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
    ...StyleSheet.absoluteFill,
    backgroundColor: BG,
    alignItems: "center",
    justifyContent: "center",
    padding: 24,
    gap: 12,
  },
  loadingText: { color: "#fffaf1", fontSize: 16, textAlign: "center" },
  error: { ...StyleSheet.absoluteFill, backgroundColor: BG },
  errorContent: {
    flexGrow: 1,
    alignItems: "center",
    justifyContent: "center",
    padding: 32,
    gap: 18,
  },
  errorTitle: { color: "#fffaf1", fontSize: 23, fontWeight: "600" },
  errorText: { color: "#d3cbc1", textAlign: "center", lineHeight: 24 },
  retry: {
    backgroundColor: "#fffaf1",
    paddingVertical: 14,
    paddingHorizontal: 26,
    borderRadius: 24,
  },
  retryText: { color: "#171411", fontWeight: "700" },
  secondaryText: { color: "#d3cbc1", fontWeight: "600" },
});
