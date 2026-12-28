// Get missing episodes' dialog (a show's "Get missing episodes", a season's "Get episodes"): app.js's
// openCompletionPlan imports this file at the first press (lean, day 37: docs/FRONTEND-PERFORMANCE.md "Day 37: #550
// payback"), so a start never downloads it. The code is app.js's as it was; app.js's helpers come with the call.
export default async function openCompletionPlan({ h, api, state, icon, plural, fmtBytes, epShort, memberLabel, addRelease, spaceButton, refreshAvailability, loadLibrary }, title, season = null, opener, chooseScope = false) {
  if (!title) return;
  const dialog = h("dialog", { class: "modal completion-dialog", "aria-labelledby": "completion-heading" });
  let submitting = false;
  const close = h("button", { class: "btn btn-secondary", type: "button", onclick: () => dialog.close() }, "Close");
  const body = h("div", { class: "modal-body" }, h("p", { class: "overline" }, "Get missing episodes"),
    h("h2", { id: "completion-heading" }, season == null ? title.title : `${title.title} · Season ${season}`),
    h("p", { class: "muted" }, "Finding missing episodes. Available and downloading episodes are skipped."),
    h("p", { role: "status", class: "muted" }, "Checking sources…"), close);
  dialog.append(body); document.body.append(dialog);
  dialog.addEventListener("cancel", e => { if (submitting) e.preventDefault(); });
  const back = () => dialog.close();
  dialog.addEventListener("close", () => {
    removeEventListener("popstate", back);
    dialog.remove(); opener?.focus();
    if (state.csrf && history.state?.overlay === "completion") history.back();
    if (state.view === "library") loadLibrary();
  });
  history.pushState({ ...history.state, overlay: "completion" }, "");
  addEventListener("popstate", back);
  dialog.showModal();
  if (chooseScope) {
    const scope = h("select", { "aria-label": "Episodes to get" },
      h("option", { value: "" }, "Choose a season or whole show"),
      ...[...new Set(title.episodes.map(e => e.season))].sort((a, b) => a - b).map(s =>
        h("option", { value: String(s) }, s === 0 ? "Specials" : `Season ${s}`)),
      h("option", { value: "all" }, "Whole show"));
    const review = h("button", { class: "btn btn-primary", type: "button", disabled: true }, "Review downloads");
    scope.addEventListener("change", () => { review.disabled = scope.value === ""; });
    body.replaceChildren(h("h2", { id: "completion-heading" }, "Get episodes"), h("p", {}, title.title),
      h("p", { class: "muted" }, "Choose a season or the whole show. Available and downloading episodes are skipped."),
      h("label", { class: "select-wrap" }, scope), h("div", { class: "modal-actions" }, close, review));
    const picked = await new Promise(resolve => {
      dialog.addEventListener("close", () => resolve(false), { once: true });
      review.addEventListener("click", () => { season = scope.value === "all" ? null : Number(scope.value); resolve(true); }, { once: true });
    });
    if (!picked || !dialog.open) return;
    body.replaceChildren(h("h2", { id: "completion-heading" }, "Get missing episodes"), h("p", { role: "status" }, "Checking sources…"), close);
    close.focus();
  }
  try {
    const plan = await api(`/api/library/series/${title.id}/plan${season == null ? "" : `?season=${season}`}`);
    if (!dialog.open) return;
    const rows = plan.downloads.map(entry => ({ ...entry, done: false, enabled: true, status: h("small", { class: "muted", role: "status" }), checkbox: h("input", { type: "checkbox", checked: true, "aria-label": `Include ${plural(entry.episodes.length, "episode")} · ${memberLabel(entry.release)}` }) }));
    const rights = h("input", { type: "checkbox", required: true });
    const error = h("p", { class: "form-error", role: "alert" });
    const submit = h("button", { class: "btn btn-primary", type: "button", disabled: true }, icon("download"), `Start ${plural(plan.downloads.length, "download")}`);
    const update = () => { submit.disabled = submitting || !rights.checked || !rows.some(r => r.checkbox.checked && !r.done); };
    rights.addEventListener("change", update);
    rows.forEach(r => r.checkbox.addEventListener("change", update));
    body.replaceChildren(...[h("p", { class: "overline" }, "Get missing episodes"), h("h2", { id: "completion-heading" }, season == null ? title.title : `${title.title} · Season ${season}`),
      h("p", {}, plan.missing ? `${plan.covered} of ${plan.missing} missing ${plan.missing === 1 ? "episode" : "episodes"} found · ${plural(plan.downloads.length, "download")} · ${plan.size ? fmtBytes(plan.size) : "Size not reported"}` : "All aired episodes are already in your library or downloading."),
      h("p", { class: "muted small" }, plan.note),
      // catalog's "Completion plan shape": notes as they are (e.g. sources still searching), one per line.
      ...(plan.notes ?? []).map(note => h("p", { class: "muted small" }, note)),
      h("div", { class: "completion-releases" }, ...rows.map(r => h("label", { class: "completion-release" }, r.checkbox,
        h("div", {}, h("strong", {}, `${r.episodes.length} missing ${r.episodes.length === 1 ? "episode" : "episodes"} · ${memberLabel(r.release)}`),
          r.warning ? h("small", { class: "completion-warning" }, icon("alert"), r.warning) : null,
          h("small", {}, r.release.kind === "series" ? (r.release.seasons.length ? `Series pack · seasons ${r.release.seasons.join(", ")}` : "Whole-series pack") : r.release.kind === "season" ? `Season ${r.release.seasons[0]} pack` : "Episode download"),
          h("small", { class: "muted" }, [r.release.size_bytes ? fmtBytes(r.release.size_bytes) : "Size unknown", r.release.availability.label].join(" · ")),
          state.admin ? h("code", {}, r.release.title) : null, r.status)))),
      plan.unresolved.length ? h("details", { class: "completion-unresolved" }, h("summary", {}, `${plan.unresolved.length} ${plan.unresolved.length === 1 ? "episode needs" : "episodes need"} another source or a separate search`), h("p", { class: "muted small" }, plan.unresolved.map(e => `${epShort(e.season, e.episode)} ${e.title}`).join(" · "))) : null,
      plan.errors.length ? h("p", { class: "muted small" }, state.admin ? `Some sources could not be checked: ${plan.errors.join(" · ")}` : "Some sources didn’t answer in time, so a few episodes may turn up later.") : null,
      rows.length ? h("label", { class: "check" }, rights, h("span", {}, "I have the right to download this content.")) : null,
      error, h("div", { class: "modal-actions" }, close, rows.length ? submit : null)].filter(Boolean));
    submit.addEventListener("click", async () => {
      if (submitting || !rights.checked) return;
      submitting = true; update(); close.disabled = true; error.textContent = "";
      let added = 0, failures = 0, full = "";
      // Recheck live inventory before submission so a second click cannot requeue known episodes.
      try {
        const fresh = await api(`/api/library/series/${title.id}/episodes`);
        if (fresh.downloads_error) throw new Error("Download status is unavailable. Please try again shortly.");
        const stillMissing = new Set(fresh.episodes.filter(e => e.status === "missing").map(e => `${e.season}:${e.episode}`));
        for (const row of rows.filter(r => r.checkbox.checked && !r.done)) {
          if (!row.episodes.some(e => stillMissing.has(`${e.season}:${e.episode}`))) { row.done = true; row.checkbox.disabled = true; row.status.textContent = "Already available or downloading — skipped"; continue; }
          if (!dialog.open) break; // closed while waiting out a 429 (below): nothing more is added
          row.status.textContent = "Adding…";
          try {
            const r = row.release;
            let res;
            // Day 20 review (docs/STREAMING.md "Day 20: review fixes"): past PT-68's cap (a member's magnets waiting for
            // their details) a row is 429. The row says the server's words, waits its Retry-After with Close usable,
            // and is added again, at most 3 times; closing stops the adds.
            for (let waits = 0; ; waits++) {
              try {
                res = await addRelease(r);
                break;
              } catch (ex) {
                if (ex?.status !== 429 || waits >= 3 || !dialog.open) throw ex;
                const seconds = Math.min(300, ex.retryAfter ?? 60);
                row.status.textContent = `${typeof ex.detail === "string" ? ex.detail : ex.message} Trying again in ${seconds} s…`;
                close.disabled = false;
                await new Promise(resolve => { setTimeout(resolve, seconds * 1000); dialog.addEventListener("close", resolve, { once: true }); });
                close.disabled = true;
                if (!dialog.open) throw ex;
              }
            }
            row.done = true; row.checkbox.disabled = true; row.status.textContent = "Added to downloads"; added++;
            row.episodes.forEach(e => stillMissing.delete(`${e.season}:${e.episode}`));
            if (state.sheet?.title.id === title.id && res.info_hash) state.sheet.tracked.add(res.info_hash);
          } catch (ex) { row.status.textContent = ex?.status === 429 && typeof ex.detail === "string" ? ex.detail : ex.message; failures++; full ||= spaceButton(ex); }
        }
        if (state.sheet?.title.id === title.id) refreshAvailability(state.sheet);
        error.textContent = failures ? `${failures} downloads could not be added. Retry will only submit unfinished items.` : `${added} downloads added.`;
        error.append(" ", full);
        submit.textContent = failures ? "Retry failed downloads" : "Downloads added";
      } catch (ex) { error.textContent = ex.message; }
      finally { submitting = false; close.disabled = false; update(); }
    });
  } catch (ex) {
    if (dialog.open) body.replaceChildren(h("h2", { id: "completion-heading" }, "Couldn’t check missing episodes"), h("p", { class: "muted" }, ex.message), close);
  }
}
