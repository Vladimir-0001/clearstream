// The staged App.tsx (scripts/stage-static.sh) is the release shell with the pinned HDMI patch merged in, and the 1.0.6
// shell's #23/#24 lines conflict with the patch's `!tv.remote` guards. scripts/stage-resolve.ts resolves exactly those
// four conflicts. test/stage-conflicts.txt is git merge-file's real output for them (marker labels shortened).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { KNOWN, resolveApp } from "../scripts/stage-resolve";
import {
  dockVisible,
  pageWidth,
  pillRoomKept,
  serversPillVisible,
} from "../src/tabs";
import type { PageState } from "../src/navigation";

const mobile = (name: string) =>
  readFileSync(new URL("../" + name, import.meta.url), "utf8");
const merged = mobile("test/stage-conflicts.txt");
const known = (name: string) => KNOWN.find((k) => k.name === name)!;
const unguarded = (code: string) =>
  code.replace(/!tv\.remote &&|&& !tv\.remote/g, "").replace(/\s+/g, "");

test("the four known conflicts resolve to the release's lines plus the patch's !tv.remote guard", () => {
  const out = resolveApp(merged);
  assert.doesNotMatch(out, /^(<<<<<<<|=======|>>>>>>>)/m);
  for (const k of KNOWN) assert.ok(out.includes(k.resolved), k.name);
  // The release's lines, the patch's imports, and nothing else: take the guard away and the release is left.
  assert.equal(known("imports").resolved, known("imports").theirs + known("imports").ours);
  for (const name of ["immersive and the Servers pill", "dock", "Servers pill prop"])
    assert.equal(unguarded(known(name).resolved), unguarded(known(name).ours), name);
  // Every guard the patch added is still there.
  assert.match(out, /const immersive = page\.player && !error && !tv\.remote;/);
  assert.match(out, /const pillShown =\s+!tv\.remote &&\s+serversPillVisible\(/);
  assert.match(out, /visible=\{\s+!tv\.remote &&\s+dockVisible\(/);
  // The #23 lines test/dock.test.ts guards stay as the release has them.
  assert.match(out, /const pillRoomShown = pillRoomKept\(page, \{ immersive, error, loading \}\);/);
  assert.match(out, /<ServersPill\s+visible=\{pillShown\}/);
  // The surrounding lines are untouched.
  const context = (text: string) => text.split("\n").filter((l) => !/^(<<<<<<<|=======|>>>>>>>)/.test(l));
  for (const line of context(merged).filter((l) => /import \{ (bridgeScript|ServersPill)|const landscape|bottomInset=|label=/.test(l)))
    assert.ok(out.includes(line), line);
});

test("any other conflict stops the stage: a fifth, a changed side, a missing one, a repeat, a leftover marker", () => {
  const fifth = "<<<<<<< mobile/App.tsx\n  const a = 1;\n=======\n  const a = 2;\n>>>>>>> native\n";
  assert.throws(() => resolveApp(merged + fifth), /unknown App\.tsx conflict/);
  // The release changes a line in a conflicting hunk: not the reviewed conflict any more.
  const changedOurs = merged.replace("pageWidth(width, { left, right }, immersive),", "pageWidth(width, { left, right }, false),");
  assert.notEqual(changedOurs, merged);
  assert.throws(() => resolveApp(changedOurs), /unknown App\.tsx conflict/);
  const changedTheirs = merged.replace("  const immersive = page.player && !error && !tv.remote;\n", "  const immersive = page.player && !tv.remote;\n");
  assert.notEqual(changedTheirs, merged);
  assert.throws(() => resolveApp(changedTheirs), /unknown App\.tsx conflict/);
  // Three of four: the release's lines merged cleanly somewhere, and the guard may have gone missing.
  const blocks = merged.match(/^<<<<<<< [\s\S]*?^>>>>>>> [^\n]*\n/gm)!;
  assert.equal(blocks.length, 4);
  assert.throws(() => resolveApp(merged.replace(blocks[3], "        visible={pillShown}\n")), /not seen: Servers pill prop/);
  assert.throws(() => resolveApp(merged + blocks[0]), /appears twice/);
  assert.throws(() => resolveApp(merged + "<<<<<<< mobile/App.tsx\n"), /merge marker/);
  assert.throws(() => resolveApp(merged + "=======\n"), /merge marker/);
});

// The resolved lines run against the real tabs.ts helpers, beside the release's own lines, over every page state: the
// const block as App.tsx declares it, then the dock's and the pill's `visible` props reading its `immersive`/`pillShown`.
type Shown = { immersive: boolean; pillShown: boolean; pillRoomShown: boolean; dock: boolean; pill: boolean };
type State = { page: PageState; error: boolean; keyboard: boolean; loading: boolean; remote: boolean; width: number; side: number };
const prop = (code: string) => code.trim().replace(/^visible=\{/, "").replace(/\}$/, "");
const shell = (pick: "ours" | "resolved") => {
  const run = new Function(
    "page", "error", "keyboard", "loading", "tv", "width", "left", "right",
    "serversPillVisible", "pillRoomKept", "dockVisible", "pageWidth",
    `${known("immersive and the Servers pill")[pick]}
    const dock = ${prop(known("dock")[pick])};
    const pill = ${prop(known("Servers pill prop")[pick])};
    return { immersive, pillShown, pillRoomShown, dock, pill };`,
  );
  return (s: State): Shown =>
    run(s.page, s.error, s.keyboard, s.loading, { remote: s.remote }, s.width, s.side, s.side,
      serversPillVisible, pillRoomKept, dockVisible, pageWidth);
};
const release = shell("ours");
const staged = shell("resolved");
function* states() {
  const flags = [false, true];
  for (const authenticated of flags) for (const signIn of flags) for (const reachNote of flags)
  for (const modal of flags) for (const menu of flags) for (const player of flags)
  for (const error of flags) for (const keyboard of flags) for (const loading of flags)
  // Portrait phone, landscape phone (844 less 47 + 47, finding #24) and an iPad-wide window.
  for (const [width, side] of [[390, 0], [844, 47], [1024, 0]]) {
    const page = { type: "state", route: "home", canBack: false, landscape: player, authenticated, signIn, reachNote, modal, menu, player } as PageState;
    yield { page, error, keyboard, loading, width, side };
  }
}

test("no TV attached: the staged shell's dock, Servers pill and immersive are the release's (#23, #24)", () => {
  let n = 0;
  for (const s of states()) {
    assert.deepEqual(staged({ ...s, remote: false }), release({ ...s, remote: false }), JSON.stringify(s));
    n++;
  }
  assert.equal(n, 1536);
  // And the release's #24 case holds: a landscape phone's signed-in page shows the dock.
  const page = { type: "state", route: "home", canBack: false, landscape: false, authenticated: true, signIn: false, modal: false, menu: false, player: false } as PageState;
  assert.equal(staged({ page, error: false, keyboard: false, loading: false, remote: false, width: 844, side: 47 }).dock, true);
});

test("a film on an HDMI TV: the phone is its remote, so the dock and the Servers pill stay hidden and it isn't immersive", () => {
  for (const s of states()) {
    const r = staged({ ...s, remote: true });
    assert.equal(r.immersive, false, JSON.stringify(s));
    assert.equal(r.dock, false, JSON.stringify(s));
    assert.equal(r.pill, false, JSON.stringify(s));
    assert.equal(r.pillShown, false, JSON.stringify(s));
    // The pill's room is the release's rule (never kept for a signed-in page).
    assert.equal(r.pillRoomShown, pillRoomKept(s.page, { immersive: false, error: s.error, loading: s.loading }));
    if (s.page.authenticated) assert.equal(r.pillRoomShown, false);
  }
});

test("this tree's App.tsx carries the known lines: the release's before staging, the resolved ones once staged", () => {
  const app = mobile("App.tsx");
  const side = app.includes("useTV(web, origin)") ? "resolved" : "ours";
  for (const k of KNOWN) assert.ok(app.includes(k[side]), `${side}: ${k.name}`);
});
