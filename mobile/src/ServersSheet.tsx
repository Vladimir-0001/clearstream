// Servers (the switcher at the right of the tab bar, README "Connect the app to your server"): the saved servers, the
// open one checked; tap one to open it, remove one, or add another.
import React from "react";
import { Alert, Modal, Pressable, StyleSheet, Text, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import Ionicons from "@expo/vector-icons/Ionicons";
import { Origin, ServerList } from "./servers";

export function ServersSheet({
  visible,
  list,
  onSelect,
  onRemove,
  onAdd,
  onClose,
}: {
  visible: boolean;
  list: ServerList;
  onSelect: (origin: Origin) => void;
  onRemove: (origin: Origin) => void;
  onAdd: () => void;
  onClose: () => void;
}) {
  return (
    <Modal
      visible={visible}
      animationType="slide"
      presentationStyle="pageSheet"
      onRequestClose={onClose}
    >
      <SafeAreaView style={s.root} edges={["bottom", "left", "right"]}>
        <View style={s.head}>
          <Text accessibilityRole="header" style={s.title}>
            Servers
          </Text>
          <Pressable accessibilityRole="button" onPress={onClose} hitSlop={10}>
            <Text style={s.done}>Done</Text>
          </Pressable>
        </View>
        {list.servers.map((server) => {
          const open = server.origin === list.current;
          return (
            <View key={server.origin} style={s.row}>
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
                  color={open ? "#71e7cf" : "#5d6270"}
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
                <Ionicons name="trash-outline" size={20} color="#858985" />
              </Pressable>
            </View>
          );
        })}
        <Pressable accessibilityRole="button" onPress={onAdd} style={s.add}>
          <Ionicons name="add-circle-outline" size={22} color="#e9eef7" />
          <Text style={s.addText}>Add a server</Text>
        </Pressable>
      </SafeAreaView>
    </Modal>
  );
}

const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: "#0e0f12", paddingHorizontal: 20 },
  head: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    paddingVertical: 18,
  },
  title: { color: "#f4f6fa", fontSize: 22, fontWeight: "700" },
  done: { color: "#71e7cf", fontSize: 16, fontWeight: "600" },
  row: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    borderTopWidth: 1,
    borderColor: "#22252b",
    minHeight: 64,
  },
  pick: { flex: 1, flexDirection: "row", alignItems: "center", gap: 12 },
  words: { flex: 1, gap: 2 },
  name: { color: "#f4f6fa", fontSize: 16, fontWeight: "600" },
  address: { color: "#858985", fontSize: 13 },
  add: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    borderTopWidth: 1,
    borderColor: "#22252b",
    minHeight: 60,
  },
  addText: { color: "#e9eef7", fontSize: 16, fontWeight: "600" },
});
