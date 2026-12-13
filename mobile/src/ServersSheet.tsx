// Servers (the switcher at the right of the tab bar, README "Connect the app to your server"): the saved servers, the
// open one checked; tap one to open it, remove one, or add another.
import { palette } from "./palette";
import React from "react";
import {
  Alert,
  Modal,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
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
        <ScrollView contentContainerStyle={s.list}>
          {list.servers.map((server) => {
            const open = server.origin === list.current;
            return (
              <View key={server.origin} style={[s.row, open && s.openRow]}>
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
                    color={open ? palette.accent : palette.caption}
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
                  style={s.remove}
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
                  <Ionicons
                    name="trash-outline"
                    size={20}
                    color={palette.caption}
                  />
                </Pressable>
              </View>
            );
          })}
        </ScrollView>
        <Pressable accessibilityRole="button" onPress={onAdd} style={s.add}>
          <Ionicons
            name="add-circle-outline"
            size={22}
            color={palette.onAccent}
          />
          <Text style={s.addText}>Add a server</Text>
        </Pressable>
      </SafeAreaView>
    </Modal>
  );
}

const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: palette.panel, paddingHorizontal: 20 },
  head: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    paddingVertical: 18,
  },
  title: { color: palette.text, fontSize: 22, fontWeight: "700" },
  done: { color: palette.accent, fontSize: 16, fontWeight: "600" },
  list: { gap: 10, paddingBottom: 16 },
  remove: {
    width: 44,
    minHeight: 44,
    alignItems: "center",
    justifyContent: "center",
  },
  openRow: { borderColor: palette.accent, backgroundColor: "#142d34" },
  row: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    borderWidth: 1,
    borderRadius: 14,
    backgroundColor: palette.raised,
    paddingLeft: 12,
    borderColor: palette.line,
    minHeight: 64,
  },
  pick: {
    flex: 1,
    minHeight: 64,
    paddingVertical: 8,
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
  },
  words: { flex: 1, gap: 2 },
  name: { color: palette.text, fontSize: 16, fontWeight: "600" },
  address: { color: palette.caption, fontSize: 13 },
  add: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    justifyContent: "center",
    borderRadius: 12,
    marginVertical: 12,
    backgroundColor: palette.accent,
    minHeight: 50,
  },
  addText: { color: palette.onAccent, fontSize: 16, fontWeight: "600" },
});
