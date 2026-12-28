// The staged App.tsx (scripts/stage-static.sh) merges the pinned HDMI patch into the release shell. The 1.0.6 shell
// (#23 Servers pill room, #24 dock width) rewrote the very lines the patch guards with `!tv.remote`, so `git merge-file`
// leaves exactly these four conflicts. Each one is listed whole, both sides and the resolution: the release's lines with
// the patch's guard added. A fifth conflict, a changed side, a missing one or a leftover marker throws, and the stage stops.
import { readFileSync, writeFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

type Known = { name: string; ours: string; theirs: string; resolved: string };

export const KNOWN: Known[] = [
  {
    name: "imports",
    ours: 'import { dockSides, pageWidth } from "./src/tabs";\n',
    theirs:
      'import { parseHandOff } from "./src/tv";\n' +
      'import { TVRemote } from "./src/TVRemote";\n' +
      'import { useTV } from "./src/useTV";\n',
    resolved:
      'import { parseHandOff } from "./src/tv";\n' +
      'import { TVRemote } from "./src/TVRemote";\n' +
      'import { useTV } from "./src/useTV";\n' +
      'import { dockSides, pageWidth } from "./src/tabs";\n',
  },
  {
    // A film on the TV leaves the phone as its remote, not full screen; the pill steps aside as the patch's did. The pill's
    // room stays the release's line: pillRoomKept is serversPillVisible without the keyboard, so it is false whenever a
    // signed-in page plays a film, and the #23 guard in test/dock.test.ts reads that line as it is.
    name: "immersive and the Servers pill",
    ours:
      "  const immersive = page.player && !error;\n" +
      "  const pillShown = serversPillVisible(page, {\n" +
      "    keyboard,\n" +
      "    immersive,\n" +
      "    error,\n" +
      "    loading,\n" +
      "  });\n" +
      "  const pillRoomShown = pillRoomKept(page, { immersive, error, loading });\n",
    theirs: "  const immersive = page.player && !error && !tv.remote;\n",
    resolved:
      "  const immersive = page.player && !error && !tv.remote;\n" +
      "  const pillShown =\n" +
      "    !tv.remote &&\n" +
      "    serversPillVisible(page, {\n" +
      "      keyboard,\n" +
      "      immersive,\n" +
      "      error,\n" +
      "      loading,\n" +
      "    });\n" +
      "  const pillRoomShown = pillRoomKept(page, { immersive, error, loading });\n",
  },
  {
    name: "dock",
    ours:
      "        visible={dockVisible(\n" +
      "          page,\n" +
      "          { keyboard, immersive, error },\n" +
      "          pageWidth(width, { left, right }, immersive),\n" +
      "        )}\n",
    theirs:
      "        visible={\n" +
      "          !tv.remote &&\n" +
      "          dockVisible(page, { keyboard, immersive, error }, width)\n" +
      "        }\n",
    resolved:
      "        visible={\n" +
      "          !tv.remote &&\n" +
      "          dockVisible(\n" +
      "            page,\n" +
      "            { keyboard, immersive, error },\n" +
      "            pageWidth(width, { left, right }, immersive),\n" +
      "          )\n" +
      "        }\n",
  },
  {
    // The guard moved into pillShown above, so the pill keeps the release's prop.
    name: "Servers pill prop",
    ours: "        visible={pillShown}\n",
    theirs:
      "        visible={\n" +
      "          !tv.remote &&\n" +
      "          serversPillVisible(page, {\n" +
      "            keyboard,\n" +
      "            immersive,\n" +
      "            error,\n" +
      "            loading,\n" +
      "          })\n" +
      "        }\n",
    resolved: "        visible={pillShown}\n",
  },
];

const CONFLICT = /^<<<<<<< [^\n]*\n([\s\S]*?)^=======\n([\s\S]*?)^>>>>>>> [^\n]*\n/gm;
const MARKER = /^(<<<<<<<|\|\|\|\|\|\|\||=======|>>>>>>>)( |$)/m;

export function resolveApp(merged: string): string {
  const used = new Set<string>();
  const out = merged.replace(CONFLICT, (_block, ours: string, theirs: string) => {
    const known = KNOWN.find((k) => k.ours === ours && k.theirs === theirs);
    if (!known) throw new Error(`unknown App.tsx conflict:\n${ours}=======\n${theirs}`);
    if (used.has(known.name)) throw new Error(`App.tsx conflict "${known.name}" appears twice`);
    used.add(known.name);
    return known.resolved;
  });
  const missing = KNOWN.filter((k) => !used.has(k.name)).map((k) => k.name);
  if (missing.length) throw new Error(`App.tsx conflicts not seen: ${missing.join(", ")}`);
  if (MARKER.test(out)) throw new Error("App.tsx still has a merge marker after resolving");
  return out;
}

// stage-static.sh: node scripts/stage-resolve.ts MERGED_FILE resolves the file in place, or exits 1 and says why.
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const file = process.argv[2];
  try {
    writeFileSync(file, resolveApp(readFileSync(file, "utf8")));
  } catch (e) {
    console.error(`stage-static: ${(e as Error).message}`);
    process.exit(1);
  }
}
