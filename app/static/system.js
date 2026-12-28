// Settings' page (#/system), day 37 lean (docs/FRONTEND-PERFORMANCE.md "Day 37: System lazy"): app.js's loadSystem
// imports this file with the status and settings.js, all three at once, and draws the page once they are in, so a
// start never downloads it (the first-load bundle was 4.7 KB lighter). app.js keeps the skeleton and the error with
// its Try again; everything the page draws is here, moved as it was. `app` is what it uses of app.js.
let HEALTH_URL, api, autoPip, autoPipKey, autoPipOffered, firstRun, fmtBytes, fmtClock, followDay, formDialog, greedyClear, greedyIndex, greedyKeys, greedyPref, greedyPrefSet, greedyUsage, h, healthLine, healthWords, icon, inAppShell, languageName, libraryHealth, openTitle, panel, plural, posterEl, qualityPicker, refreshFollows, saveFollow, setIdentity, setReadyAhead, signOut, sizePicker, state, timeEl, toast, unfollow;

// Day 8 (docs/LIBRARY-HEALTH.md "Day 8: server"): the administrator's /api/health carries `player_reports`, per
// account and device, how often its player loaded the film again after the app was left (`left_reload`) and how
// often Picture in Picture was refused (`pip_refused`). Nothing when there are none (or for a member).
function playerReportsList(reports) {
  if (!reports?.length) return [];
  return [
    h("p", { class: "muted small player-reports-intro" }, "Devices whose player reported trouble:"),
    h("ul", { class: "health-spots player-reports", "aria-label": "Player reports by device" }, ...reports.map((r) =>
      h("li", { class: "health-spot" },
        h("div", {}, h("strong", {}, `${r.device} · ${r.account}`),
          h("small", {}, [
            r.left_reload ? `${plural(r.left_reload, "film loaded again", "films loaded again")} after the app was left` : null,
            r.pip_refused ? `Picture in Picture refused ${plural(r.pip_refused, "time")}` : null,
          ].filter(Boolean).join(" · "), " · last ", timeEl(r.last_at, { inline: true })))))),
    // Day 9 follow-up, PT-27 (docs/SECURITY.md): the server lists each account's newest few devices, so one account
    // signing in from many browsers can't push the others off. What it left out is said, never silently dropped.
    ...[...new Map(reports.filter((r) => r.hidden > 0).map((r) => [r.account, r.hidden]))].map(([account, n]) =>
      h("p", { class: "muted small player-reports-more" }, `${account}: ${plural(n, "more device")} not shown`)),
  ];
}
// Settings → Player's Picture in Picture line (day 7, user team U7-2; docs/IOS-PLAYBACK.md "Day 7 follow-up"). Chrome's
// leave action comes only as the tab is hidden (another tab, a minimised window), not when another app takes the focus,
// so it says "tab" as its checkbox does (it said "another tab or app"). In a Home Screen web app on iPhone or iPad PiP
// can't start at all (WebKit bug 303885) and the player hides its button: the line says so and where it does work.
// Day 28 (docs/UI.md): that is the only line left. Chrome's checkbox says what it does, and elsewhere PiP is the
// player's own button, which needs no paragraph.
function pipSettingsHelp() {
  const nav = globalThis.navigator ?? {};
  const ios = /iPhone|iPod|iPad/.test(nav.userAgent || "") || (/Macintosh/.test(nav.userAgent || "") && nav.maxTouchPoints > 1);
  const homeScreen = !globalThis.ReactNativeWebView && (nav.standalone === true || !!globalThis.matchMedia?.("(display-mode: standalone)").matches);
  if (nav.vendor === "Apple Computer, Inc." && ios && homeScreen) {
    const device = /iPhone|iPod/.test(nav.userAgent || "") ? "iPhone" : "iPad";
    return `Picture in Picture doesn’t work in a Home Screen app on ${device}. Open Static in Safari to use it.`;
  }
  return "";
}
// Folders on the same disk are one disk to the reader: "Downloads, App data, Settings" with one bar.
const FOLDER_NAMES = { downloads: "Downloads", data: "App data", config: "Settings" };
function storageDisks(volumes) {
  const disks = new Map();
  for (const v of volumes) {
    const key = v.device ?? `${v.total_bytes}:${v.free_bytes}`;
    const label = FOLDER_NAMES[v.name] ?? v.name.replace(/^media(\d+)$/, "Media $1");
    if (disks.has(key)) disks.get(key).names.push(label);
    else disks.set(key, { ...v, names: [label] });
  }
  return [...disks.values()].map((d) => ({ ...d, name: d.names.join(", ") }));
}
// Settings are grouped: what's yours, then the server (administrator only), then about.
function settingsGroup(title, ...panels) {
  const id = `settings-${title.toLowerCase().replace(/\W+/g, "-")}`;
  return h("section", { class: "settings-group", "aria-labelledby": id },
    h("h2", { class: "settings-group-title", id }, title), h("div", { class: "cards" }, ...panels));
}
// Day 20 (U20-7): two plain sentences, not a terms page; each title page already says whether it is on your NAS.
const MEMBER_NOTICE = "Only download and watch what you have the right to.";
export default function draw(app, s, m, root) {
  ({ HEALTH_URL, api, autoPip, autoPipKey, autoPipOffered, firstRun, fmtBytes, fmtClock, followDay, formDialog, greedyClear, greedyIndex, greedyKeys, greedyPref, greedyPrefSet, greedyUsage, h, healthLine, healthWords, icon, inAppShell, languageName, libraryHealth, openTitle, panel, plural, posterEl, qualityPicker, refreshFollows, saveFollow, setIdentity, setReadyAhead, signOut, sizePicker, state, timeEl, toast, unfollow } = app);
  const storage = panel(
    "library",
    "Storage",
    ...storageDisks(s.storage).map((v) => {
      const pct = Math.min(100, (100 * v.used_bytes) / v.total_bytes),
        bar = h("div", { class: "progress-fill" });
      bar.style.width = `${pct}%`;
      return h(
        "div",
        { class: "volume" },
        h(
          "div",
          { class: "volume-head" },
          h("span", {}, v.name),
          h("small", {}, `${fmtBytes(v.free_bytes)} free of ${fmtBytes(v.total_bytes)}`),
        ),
        h(
          "div",
          { class: `progress ${pct > 90 ? "is-error" : "is-active"}`, role: "meter", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(pct)), "aria-label": `${v.name} used` },
          bar,
        ),
      );
    }),
    h(
      "p",
      { class: "muted small" },
      // Day 31: the server's plain words: a disk nearly full, a connector key that stopped working (system.py joins them)
      s.storage_note || `Downloads keep at least ${fmtBytes(s.min_free_bytes)} free.`,
    ),
  );
  const ahead = h("input", { type: "checkbox", role: "switch", id: "ready-ahead-toggle" });
  const aheadNote = h("p", { class: "muted small", role: "status" });
  // Day 27 (F3): the server's one sentence (readyahead.py ``note``), which also says when free space pauses it.
  // Day 38 (docs/GET-AND-PLAY.md "Binge-ahead"): binge-ahead's own switch, its own consent, apart from openings
  const binge = h("input", { type: "checkbox", role: "switch", id: "binge-ahead-toggle" });
  const showAhead = (r) => {
    ahead.checked = r.enabled;
    binge.checked = r.binge;
    aheadNote.textContent = r.enabled ? r.note : "";
  };
  if (!state.playerOnly) api("/api/ready-ahead").then(showAhead).catch(() => {});
  const flip = (box, send) => box.addEventListener("change", async () => {
    box.disabled = true;
    try { showAhead(await send(box.checked)); } catch (ex) { box.checked = !box.checked; toast(ex.message); } finally { box.disabled = false; }
  });
  flip(ahead, setReadyAhead);
  flip(binge, (on) => api("/api/ready-ahead/binge", { method: "PUT", json: { on, attest_rights: on } }));
  const playback = panel(
    "zap",
    "Ready before you press Play",
    h("label", { class: "check check-switch" }, h("span", {}, "Have My List and my next episodes ready to play instantly"), ahead),
    // Day 20 (U20-7): one sentence for what it does; the rights it confirms stay said, in plain words.
    h("p", { class: "muted small" }, "Keeps the opening of up to six titles ready in your library so Play starts at once. Only for titles you may download; turning it off clears unplayed ones."),
    aheadNote,
    h("label", { class: "check check-switch" }, h("span", {}, "Have the next episode ready while I watch"), binge),
    h("p", { class: "muted small" }, "Downloads the whole next episode while you watch: about one episode of space (usually 1–4 GB). Only for shows you may download; turning it off clears it."),
  );
  const pip = h("input", { type: "checkbox", role: "switch", id: "auto-pip-toggle", checked: autoPip() });
  pip.addEventListener("change", () => {
    try { localStorage.setItem(autoPipKey, pip.checked ? "1" : "0"); } catch { toast("This browser can’t save settings."); }
  });
  const greedyMode = h("select", { id: "greedy-mode", "aria-label": "Download ahead while watching" },
    [["auto", inAppShell() ? "Automatic (on in this app)" : "Automatic (off in a browser)"], ["on", "On, on this device"], ["off", "Off"]].map(([value, label]) =>
      h("option", { value, selected: greedyPref(greedyKeys.mode, "auto") === value }, label)));
  const greedySpace = h("select", { id: "greedy-space", "aria-label": "Space for downloaded video" },
    [1, 2, 4, 8, 16, 32].map((gb) => h("option", { value: gb, selected: +greedyPref(greedyKeys.budget, "4") === gb }, `${gb} GB`)));
  const greedyNote = h("p", { class: "muted small" });
  const greedyClearBtn = h("button", { class: "btn btn-quiet btn-sm", type: "button" }, "Clear downloaded video");
  const showGreedy = () => {
    const films = Object.keys(greedyIndex()).length, used = greedyUsage();
    const failed = greedyPref(greedyKeys.failed, "") === navigator.userAgent;
    greedyNote.replaceChildren(failed
      ? "This device couldn’t play downloaded-ahead video, so the player streams normally. Changing this setting tries again."
      : films ? `Using ${fmtBytes(used)} for ${plural(films, "film")} on this device.` : "Nothing downloaded on this device yet.");
    greedyClearBtn.hidden = !films;
  };
  greedyMode.addEventListener("change", () => {
    greedyPrefSet(greedyKeys.mode, greedyMode.value);
    for (const key of [greedyKeys.failed, greedyKeys.failures, greedyKeys.noAltSource]) greedyPrefSet(key, null);
    showGreedy();
  });
  greedySpace.addEventListener("change", () => greedyPrefSet(greedyKeys.budget, greedySpace.value));
  greedyClearBtn.addEventListener("click", async () => {
    greedyClearBtn.disabled = true;
    await greedyClear().catch(() => {});
    greedyClearBtn.disabled = false;
    showGreedy();
  });
  showGreedy();
  const healthBox = h("div", { class: "health-list" }, h("div", { class: "sk sk-line sk-mid" })), healthMore = h("details", {});
  // Day 16 (docs/IOS-PLAYBACK.md "Day 16: web", item 1; the owner's recording: 83 s of a greyed button). A Check again
  // under way, by media id ({ name, started, words }), so a redraw meanwhile keeps its spinner and words, and the
  // last one's outcome (`healthDone`), said under the summary until the next. The words come from /api/health's
  // `checking` (the file the checker holds now; one file at a time, background or asked), never a made-up share.
  // Day 16 review: the checks outlive this panel (state.healthChecks), so Settings opened again while one runs draws
  // its row busy and follows it, rather than offering Check again for the same file.
  const healthChecks = state.healthChecks ??= new Map();
  const healthDone = h("p", { class: "muted small health-done", role: "status", tabindex: "-1", hidden: true });
  const checkWords = {
    asked: "Checking… this can take a minute or two.",
    now: "Checking now: this can take a minute or two.", // day 28: not how it checks
    waiting: (other) => `Waiting for the check of ${other ? `“${other}”` : "another file"} to finish first: one file is checked at a time.`,
  };
  const paintCheck = (id) => {
    const run = healthChecks.get(id);
    const row = healthBox.querySelector(`.health-row[data-id="${id}"]`);
    if (!run || !row) return;
    const words = row.querySelector(".health-progress-words"), took = row.querySelector(".health-progress-time");
    if (words && words.textContent !== run.words) words.textContent = run.words; // announced only when it changes
    if (took) took.textContent = ` · ${fmtClock((Date.now() - run.started) / 1000)} so far`;
  };
  // Day 16 review: the page is left (another page hides Settings; Settings opened again draws a new panel).
  const healthShown = () => healthBox.isConnected && !healthBox.closest("[hidden]");
  const following = new Map();
  // This panel's ticking (the time so far, each second) and asking (/api/health's `checking`, every 5 s) for a check
  // under way, asked here or on an earlier visit. Both stop once the panel is left; the check still finishes on the
  // server, and the panel shown then says its outcome.
  const followCheck = (id, run) => {
    if (following.has(id)) return;
    const mine = {};
    following.set(id, mine);
    const stop = () => {
      clearInterval(tick);
      clearInterval(poll);
      if (following.get(id) === mine) following.delete(id);
    };
    const tick = setInterval(() => (healthShown() ? paintCheck(id) : stop()), 1000);
    const poll = setInterval(async () => {
      if (!healthShown()) return stop();
      const data = await api(HEALTH_URL).catch(() => null);
      if (!data || healthChecks.get(id) !== run) return;
      const other = data.items?.find((i) => i.id === data.checking);
      run.words = data.checking === id ? checkWords.now
        : data.checking != null ? checkWords.waiting(healthChecks.get(data.checking)?.name ?? other?.title ?? "")
        : run.words; // between two files: the last words still hold
      paintCheck(id);
    }, 5000); // CHECK_POLL_MS
    run.done.then(async (said) => {
      if (following.get(id) !== mine) return; // left meanwhile
      stop();
      run.said = true;
      healthDone.textContent = said;
      healthDone.hidden = false;
      await showHealth(true);
      // The redraw took the row's button with it (the file may have left the list): keep keyboard and screen reader
      // users at the outcome, not the top of the page. Not when they have moved the focus elsewhere meanwhile.
      const lost = !document.activeElement || document.activeElement === document.body || !document.activeElement.isConnected;
      if (lost && healthDone.isConnected) healthDone.focus({ preventScroll: true });
    });
  };
  const runCheck = (item) => {
    if (healthChecks.has(item.id)) return;
    const name = item.subtitle ? `${item.title} · ${item.subtitle}` : item.title;
    const run = { name, started: Date.now(), words: checkWords.asked, said: false };
    const verdict = { ok: "no problems found", bad: "damaged", unreadable: "unreadable", warning: "a possible problem" };
    run.done = api(`/api/media/${item.id}/health/check`, { method: "POST" }).then((result) => {
      const took = fmtClock((Date.now() - run.started) / 1000);
      const was = verdict[item.status] ?? item.status, now = verdict[result.status] ?? result.status;
      return result.status === "ok" ? `“${name}” checked in ${took}: no problems found now (was ${was}).`
        : result.status === item.status ? `“${name}” checked in ${took}: still ${now}. ${healthLine(result)}.`
        : `“${name}” checked in ${took}: now ${now} (was ${was}). ${healthLine(result)}.`;
    }, (ex) => `The check of “${name}” didn’t finish after ${fmtClock((Date.now() - run.started) / 1000)}: ${ex.message}`)
      .finally(() => healthChecks.delete(item.id));
    healthChecks.set(item.id, run);
    healthDone.hidden = true;
    paintCheck(item.id);
    followCheck(item.id, run);
    // No panel was shown to say it: the next one draws the list from a fresh answer, not the cached one.
    run.done.then(() => { if (!run.said) libraryHealth(true); });
  };
  // `focus` (day-5 review F8): after Confirm or Clear, the spot ({ id, at }) whose button took the focus with it when
  // the list was drawn afresh.
  const showHealth = async (fresh = false, focus = null) => {
    const data = await libraryHealth(fresh);
    if (!data) return healthBox.replaceChildren(h("p", { class: "muted small" }, "Library health is unavailable."), healthDone);
    const c = data.counts || {};
    const problems = (c.bad || 0) + (c.unreadable || 0);
    // Day 16: `checking` is a media id; the summary said “34004”. Its name when the list has it, else "a file".
    const checking = data.checking == null ? null
      : healthChecks.get(data.checking)?.name ?? data.items.find((i) => i.id === data.checking)?.title ?? null;
    const summary = [
      // `checked` (day 6): an unchecked file a player reported now counts as a warning, so the sum overstates it.
      `${data.checked ?? (c.ok || 0) + (c.warning || 0) + problems} of ${data.total} files checked`,
      problems ? `${problems} damaged` : "none damaged",
      c.warning ? `${c.warning} with possible problems` : null,
      data.checking == null ? null : checking ? `checking “${checking}” now` : "checking a file now",
      // Day 28 (docs/LIBRARY-HEALTH.md "Day 28: subtitles"): per language the family uses, never whose it is.
      ...Object.entries(data.subtitles?.languages || {}).map(([code, n]) => n && `${n} without ${languageName(code)} subtitles`),
    ].filter(Boolean).join(" · ");
    const subRows = (data.subtitles?.items || []).slice(0, 30).map((item) => {
      // Round 2: the administrator's alone (the server sends `subtitles` to no member).
      const find = data.subtitles.can_find ? h("button", { class: "btn btn-secondary btn-sm", type: "button" }, "Find subtitles") : null;
      find?.addEventListener("click", async () => {
        find.disabled = true;
        try {
          const { found } = await api(`/api/media/${item.id}/subtitles/find`, { method: "POST" });
          toast(found.length ? `${found.map(languageName).join(", ")} subtitles found.` : "None found yet.");
        } catch (ex) { toast(ex.message, "error"); }
        showHealth(true);
      });
      return h("div", { class: "health-row is-warning" }, icon("alert"),
        h("div", {}, h("strong", {}, item.subtitle ? `${item.title} · ${item.subtitle}` : item.title),
          h("small", {}, `No ${item.missing.map(languageName).join(" or ")} subtitles`)),
        h("div", { class: "health-actions" }, find));
    });
    // Spots players reported (docs/LIBRARY-HEALTH.md "Day 5"): the administrator's answer carries them per file.
    // Confirm warns every account; Clear forgets the spot (a false alarm). Files with spots are listed past the 30.
    const spotRow = (item, spot) => {
      const at = fmtClock(spot.at_seconds);
      const act = async (button, path, method, json, done) => {
        button.disabled = true;
        try {
          await api(path, { method, json });
          toast(done);
        } catch (ex) { toast(ex.message, "error"); }
        showHealth(true, { id: item.id, at: spot.at_seconds });
      };
      const confirm = spot.confirmed ? null : h("button", { class: "btn btn-secondary btn-sm", type: "button", "aria-label": `Confirm the spot at ${at}` }, "Confirm");
      confirm?.addEventListener("click", () => act(confirm, `/api/media/${item.id}/health/played/confirm`, "POST",
        { at_seconds: spot.at_seconds }, `Everyone is now warned about ${at} in “${item.title}”.`));
      const clear = h("button", { class: "btn btn-quiet btn-sm", type: "button", "aria-label": `Clear the spot at ${at}` }, "Clear");
      clear.addEventListener("click", () => act(clear, `/api/media/${item.id}/health/played?at=${spot.at_seconds}`, "DELETE",
        undefined, `Cleared ${at} in “${item.title}”. A player that fails there again reports it again.`));
      const who = spot.reporters ? `${plural(spot.reporters, "account")}` : null;
      return h("li", { class: `health-spot${spot.confirmed ? " is-confirmed" : ""}`, "data-at": spot.at_seconds },
        h("div", {}, h("strong", {}, at),
          h("small", {}, [who, `${plural(spot.reports, "report")}`].filter(Boolean).join(" · "), " · last ", timeEl(spot.reported_at, { inline: true })),
          h("small", {}, spot.confirmed ? "Everyone is warned" : "Only the accounts that reported it are warned")),
        h("div", { class: "health-actions" }, confirm, clear));
    };
    const spots = (item) => item.played?.length
      ? h("ul", { class: "health-spots", "aria-label": `Spots players reported in ${item.title}` }, ...item.played.map((spot) => spotRow(item, spot)))
      : null;
    const rows = data.items.filter((item, i) => i < 30 || item.played?.length).map((item) => {
      // Day 16: while its check runs (runCheck), the button stays disabled with a spinner and the row says what is
      // happening and for how long; a redraw meanwhile draws it the same way.
      const running = healthChecks.get(item.id);
      const again = running
        ? h("button", { class: "btn btn-quiet btn-sm", type: "button", disabled: true, "aria-busy": "true" },
          h("span", { class: "btn-spinner", "aria-hidden": "true" }), h("span", {}, "Checking…"))
        : h("button", { class: "btn btn-quiet btn-sm", type: "button" }, icon("refresh"), "Check again");
      if (!running) again.addEventListener("click", () => {
        again.disabled = true;
        again.setAttribute("aria-busy", "true");
        again.replaceChildren(h("span", { class: "btn-spinner", "aria-hidden": "true" }), h("span", {}, "Checking…"));
        again.closest(".health-row")?.querySelector(".health-progress")?.removeAttribute("hidden");
        runCheck(item);
      });
      const progress = h("p", { class: "health-progress", hidden: !running },
        h("span", { class: "health-progress-words", role: "status" }, running?.words ?? ""),
        h("span", { class: "health-progress-time", "aria-hidden": "true" }));
      const r = item.replace || {};
      const find = r.title_id
        ? h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: () => openTitle({ kind: r.kind, id: r.title_id, title: item.title }) }, "Find another copy")
        : h("a", { class: "btn btn-secondary btn-sm", href: `#/${r.kind === "series" ? "tv" : "movies"}?q=${encodeURIComponent(r.query || item.title)}` }, "Search for it");
      return h("div", { class: `health-row is-${item.status}`, "data-id": item.id }, icon("alert"),
        h("div", {}, h("strong", { tabindex: "-1" }, item.subtitle ? `${item.title} · ${item.subtitle}` : item.title),
          h("small", {}, `${healthWords[item.status] || item.status} · ${healthLine(item)}`)),
        h("div", { class: "health-actions" }, find, again), progress, spots(item));
    });
    // Day 7 (U6-7): the files listed before, in order, and where the page was scrolled, so the last Clear of a
    // file (its row leaves the list) neither drops the focus to the page nor jumps the page.
    const listed = [...healthBox.querySelectorAll(".health-row")].map((r) => r.dataset.id);
    const scroller = document.scrollingElement, scrolled = scroller?.scrollTop ?? 0;
    const summaryLine = h("p", { class: "muted small", tabindex: "-1" }, summary);
    // Day 30 (BRIEFS area 4): the rows behind one disclosure under the summary, kept open or shut across redraws.
    const n = rows.length + subRows.length;
    healthMore.replaceChildren(h("summary", {}, `Files to look at (${n})`), ...rows, ...subRows);
    healthBox.replaceChildren(summaryLine, healthDone, n ? healthMore : "", ...playerReportsList(data.player_reports));
    // Checks still running keep their words and time, and one asked on an earlier visit is followed from here.
    for (const [id, run] of healthChecks) { paintCheck(id); if (healthShown()) followCheck(id, run); }
    if (scroller) scroller.scrollTop = scrolled;
    // The focus goes to that spot's next button (Clear, once confirmed), else the next spot's, else the file's
    // heading; once the file has left the list, the next file's heading (else the one before, else the summary,
    // which then says what is left). Not when the viewer has moved it elsewhere meanwhile.
    const lost = !document.activeElement || document.activeElement === document.body || !document.activeElement.isConnected;
    if (focus && lost) {
      const shown = [...healthBox.querySelectorAll(".health-row")];
      const byId = (id) => shown.find((r) => r.dataset.id === String(id));
      const row = byId(focus.id);
      const left = [...(row?.querySelectorAll(".health-spot") ?? [])];
      const spot = left.find((li) => +li.dataset.at === focus.at) ?? left.find((li) => +li.dataset.at > focus.at);
      const was = listed.indexOf(String(focus.id));
      const neighbour = row || was < 0 ? null
        : [...listed.slice(was + 1), ...listed.slice(0, was).reverse()].map(byId).find(Boolean);
      const target = spot?.querySelector("button") ?? row?.querySelector("strong") ?? neighbour?.querySelector("strong") ?? summaryLine;
      target.focus({ preventScroll: true });
      // Kept in view without moving the page more than it must.
      if (typeof target.scrollIntoView === "function") target.scrollIntoView({ block: "nearest" });
    }
  };
  if (state.admin && !state.playerOnly) showHealth();  // the Server group, administrator only
  const healthPanel = panel(
    "check",
    "Library health",
    h("p", { class: "muted small" }, "Every file is checked when it arrives and again in a slow pass: picture and sound must decode cleanly to the end. Damaged copies are listed here and flagged on their title page."),
    healthBox,
  );
  // The player-only page (app/playeronly.py) keeps nothing ahead: only what the device itself can do is left here.
  const player = state.playerOnly && !autoPipOffered() && !pipSettingsHelp() ? null : panel(
    "play",
    "Player",
    // Day 6: only where a browser can do it (autoPipOffered); on phones it never happened. 2026-12-23: the iPhone app
    // too, where leaving the app is what starts it (docs/IOS-PLAYBACK.md "The iPhone app keeps playing in PiP").
    autoPipOffered() ? h("label", { class: "check check-switch" }, h("span", {}, inAppShell() ? "Keep playing in Picture in Picture when I leave the app" : "Keep playing in Picture in Picture when I switch tabs"), pip) : null,
    pipSettingsHelp() ? h("p", { class: "muted small" }, pipSettingsHelp()) : null,
    ...(state.playerOnly ? [] : [
      h("label", { class: "field" }, h("span", {}, "Download ahead while watching"), greedyMode),
      h("label", { class: "field" }, h("span", {}, "Space for downloaded video"), greedySpace),
      h("p", { class: "muted small" }, "Keeps the rest of the film here, so a slow connection doesn’t interrupt it."),
      greedyNote,
      greedyClearBtn,
    ]),
  );
  const rated = m.ratings?.({ h, api, panel, toast, state, formDialog }); // day 36: the administrator's levels and PIN, or a member's own level
  // Day 29: Connectors (app/static/connectors.js) is the administrator's alone, so only the administrator loads it.
  const plugs = h("div", { class: "panel sk", "data-title": "Connectors" });
  if (state.admin && !state.playerOnly) import("/static/connectors.js").then((m) => plugs.replaceWith(m.default({ h, api, panel, toast })), () => plugs.remove());
  // Day 30 (docs/UI.md "Day 30: Settings, one language"): the account's language and subtitle look first, and the
  // page's index, from settings.js (day 28's language select moved there).
  root._tocStop?.();
  root.replaceChildren(
    settingsGroup("Your account", m.language?.({ h, api, panel, toast, state, setIdentity, languageName }), state.admin ? null : rated, player, m.idle?.({ h, panel, toast }), state.playerOnly ? null : playback, m.devices?.({ h, api, panel, toast, formDialog, signOut, timeEl, icon, state }),
      // Round 12: the Auto-get card, moved as it was to settings.js (its followRow too).
      state.playerOnly ? null : m.follows?.({ h, api, panel, toast, icon, refreshFollows, posterEl, openTitle, saveFollow, unfollow, qualityPicker, sizePicker, followDay })),
    // Day 30: Health (settings.js loads health.js) took the Services card's place: the parts, measured, and Fix it.
    ...(state.admin ? [settingsGroup("Server", m.health?.({ h, api, panel, toast, timeEl, formDialog }, s), rated, ...(state.playerOnly ? [] : [storage, healthPanel, plugs]))] : []),
    // Day 20 (U20-7): one quiet About panel instead of two cards of paragraphs. The page's footer already says where
    // details and artwork come from; the administrator also gets which catalog.
    settingsGroup("About",
      panel(
        "film",
        "Static",
        state.admin && !state.playerOnly ? h("p", { class: "muted small" }, "Descriptions, artwork and trailers come from Cinemeta, Stremio’s public catalog; more artwork from Connectors.") : null,
        // Day 29: TMDB's terms ask for this line wherever its pictures show.
        h("p", { class: "muted small" }, "This product uses the TMDB API but is not endorsed or certified by TMDB."),
        // The server's notice speaks of indexes and seeding; members get the same terms in plain words.
        h("p", { class: "muted small" }, state.admin || state.playerOnly ? s.legal_notice : MEMBER_NOTICE),
        state.admin && !state.playerOnly ? h("div", { class: "device-buttons" },
          h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: () => firstRun(true) }, "Run setup again"),
          m.report?.({ h, api, toast })) : null,
      ),
    ),
  );
  if (state.view === "system") m.index?.(h, root);
}
