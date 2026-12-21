// Servers (the switcher in the account menu, README "Connect the app to your server"): the saved servers, the
// open one checked; tap one to open it, remove one, or add another.
import React from "react";
import {
  Alert,
  ScrollView,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import Ionicons from "@expo/vector-icons/Ionicons";
import { GlassAction } from "./Glass";
import { Origin, ServerList } from "./servers";

export function ServersSheet({
  list,
  onSelect,
  onRemove,
  onAdd,
  onClose,
}: {
  list: ServerList;
  onSelect: (origin: Origin) => void;
  onRemove: (origin: Origin) => void;
  onAdd: () => void;
  onClose: () => void;
}) {
  return (
    <SafeAreaView style={s.root} edges={["bottom", "left", "right"]}>
      <View style={s.head}>
        <Text accessibilityRole="header" style={s.title}>
          Servers
        </Text>
        <GlassAction onPress={onClose}>
          <Text style={s.done}>Done</Text>
        </GlassAction>
      </View>
      <ScrollView>
        {list.servers.map((server) => {
          const open = server.origin === list.current;
          return (
            <View key={server.origin} style={[s.row, open && s.current]}>
              <Pressable
                accessibilityRole="button"
                accessibilityLabel={`${server.name}${open ? ", open now" : ""}`}
                accessibilityState={{ selected: open }}
                onPress={() => onSelect(server.origin)}
                style={s.pick}
              >
                <Ionicons
                  name={open ? "checkmark-circle" : "ellipse-outline"}
                  size={22}
                  color={open ? "#71e7cf" : "#b6aea6"}
                />
                <View style={s.words}>
                  <Text style={s.name}>{server.name}</Text>
                  <Text numberOfLines={1} style={s.address}>
                    {server.origin}
                  </Text>
                </View>
              </Pressable>
              <Pressable
                accessibilityRole="button"
                accessibilityLabel={`Remove ${server.name}`}
                hitSlop={8}
                onPress={() =>
                  Alert.alert(
                    `Remove ${server.name}?`,
                    "The app forgets this address. Your account and everything on the server stay as they are.",
                    [
                      { text: "Cancel", style: "cancel" },
                      {
                        text: "Remove",
                        style: "destructive",
                        onPress: () => onRemove(server.origin),
                      },
                    ],
                  )
                }
              >
                <Ionicons name="trash-outline" size={20} color="#d3cbc1" />
              </Pressable>
            </View>
          );
        })}
        <GlassAction onPress={onAdd}>
          <Ionicons name="add-circle-outline" size={22} color="#fffaf1" />
          <Text style={s.addText}>Add a server</Text>
        </GlassAction>
      </ScrollView>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#0a0a0c", paddingHorizontal: 20 },
  head: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    paddingVertical: 18,
  },
  title: { color: "#fffaf1", fontSize: 22, fontWeight: "700" },
  done: { color: "#71e7cf", fontSize: 16, fontWeight: "600" },
  row: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    paddingHorizontal: 12,
    marginBottom: 8,
    borderTopWidth: 1,
    borderColor: "#22252b",
    minHeight: 72,
  },
  current: {
    backgroundColor: "#71e7cf12",
    borderRadius: 18,
    borderTopWidth: 0,
  },
  pick: { flex: 1, flexDirection: "row", alignItems: "center", gap: 12 },
  words: { flex: 1, gap: 2 },
  name: { color: "#fffaf1", fontSize: 16, fontWeight: "600" },
  address: { color: "#c2bab2", fontSize: 13 },
  addText: { color: "#fffaf1", fontSize: 16, fontWeight: "600" },
});
