// Loaded by the two players on the first press only. Classic script on TV (Chromium 53),
// dynamic import on web. No account data lives outside the open player.
window.playerEpisodes = function (o) {
  "use strict";
  const { api, menu, focus, f, s, CS, playNext } = o;
  const close = o.close || (() => menu.close());
  const tv = !!f;
  const group = tv && s.group;
  const local = tv ? CS.sortedEpisodes(group && group.files) : o.local;
  const current = tv ? Object.assign({}, local.find((ep) => ep.file.media.id === s.media.id), s.shown) : o.current;
  const id = current.title_id || (tv ? group && group.title && group.title.id : current.title && current.title.id);
  const short = tv ? CS.episodeShort : (ep) => o.epShort(ep.season, ep.episode);
  function choose(title, ep, mid) {
    const show = title ? title.title : tv ? group.name : current.title;
    const media = mid && { id: mid, kind: "video", title: show };
    if (!tv) playNext(false, { title, ep, show, media });
    else if (media) playNext(false, { file: { media } });
    else o.getGap(false, { titleId: title.id, show, season: ep.season, episode: ep.episode, fetch: true });
  }
  const box = document.createElement("div");
  if (!tv) box.className = "modal-body";
  const element = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    el.textContent = text;
    return el;
  };
  // #109 (docs/EPISODES.md): the show page's watch marks (app.js episodeSeen: FINISHED_AT 0.95, resumable from
  // min(120 s, 10 %)), from the viewer's own point the server adds to each episode with a file.
  function seen(ep) {
    const d = ep.duration, p = ep.position;
    if (!(d > 0 && p > 0)) return null;
    if (p >= d * 0.95) return { text: "Watched" };
    if (p < Math.min(120, d * 0.1)) return null;
    const left = Math.max(1, Math.ceil(d - p));
    return { text: left < 60 ? left + " sec left" : Math.ceil(left / 60) + " min left", share: p / d };
  }
  function bar(share) {
    const track = element("span", "", "episode-bar"), fill = element("i", "");
    fill.style.width = Math.min(100, Math.round(share * 1000) / 10) + "%";
    track.appendChild(fill);
    return track;
  }
  function render(title, rows) {
    box.textContent = "";
    box.appendChild(element(tv ? "h3" : "h2", title));
    let selected, focused;
    rows.forEach((it) => {
      const row = tv ? o.row() : element("button", "", "player-menu-item");
      if (it.on) {
        selected = row;
        row.setAttribute("aria-current", "true");
      }
      if (tv) {
        row.appendChild(element("span", it.on ? "✓" : "", "tick"));
        f(row, it.run);
        row._onfocus = () => {
          if (focused) focused.style.boxShadow = "";
          focused = row;
          row.style.boxShadow = "inset 0 0 0 4px var(--focus)";
          menu.scrollTop = row.offsetTop - (menu.clientHeight - row.offsetHeight) / 2;
        };
      } else {
        row.disabled = !it.run;
        row.onclick = it.run;
      }
      const name = tv ? o.label(it.label) : element("span", it.label);
      if (it.status) {
        name.appendChild(document.createElement("br"));
        name.appendChild(element("small", it.status));
      }
      if (it.share != null) name.appendChild(bar(it.share));
      // Web only, and only an episode this viewer has started: an unwatched one's summary can spoil it (the TV's rows
      // are one fixed height, with no room for it calmly).
      if (it.summary) name.appendChild(element("span", it.summary, "episode-summary"));
      if (!tv && (it.share != null || it.summary)) name.className = "player-episode";
      else if (it.share != null) name.style.flex = "1 1 auto";
      row.appendChild(name);
      box.appendChild(row);
    });
    const first = selected || box.children[1];
    if (tv) focus(first);
    else first.focus();
  }
  const token = menu.firstChild;
  const live = () => menu.firstChild === token && (tv ? !menu.classList.contains("hidden") : menu.open);
  function draw(data) {
    if (!live()) return;
    const list = data && data.episodes;
    if (!list || !list.length) return unavailable();
    const seasons = Array.from(new Set(list.map((ep) => ep.season)));
    menu.replaceChild(box, token);
    const seasonName = (n) => n ? "Season " + n : "Specials";
    function season(n) {
      const pick = () => render("Seasons", seasons.map((s) => ({ label: seasonName(s), on: s === n, run: () => season(s) })));
      const rows = seasons.length > 1 ? [{ label: seasonName(n) + "  ▾", run: pick }] : [];
      list.filter((ep) => ep.season === n).forEach((ep) => {
        const id = ep.resume_media_id != null ? ep.resume_media_id : ep.media_ids && ep.media_ids[0]; // the show page's pick (#920 follow-up, #936 R2)
        const on = data.title ? n === current.season && ep.episode === current.episode : (ep.media_ids || []).includes(tv ? s.media.id : o.mediaId);
        const future = ep.status === "upcoming";
        const mark = id && seen(ep);
        const status = on ? "Now playing" : mark ? mark.text : id ? "Ready" : future ? "Not aired yet"
          : ep.status === "downloading" ? "Downloading" : o.noVpn ? "Not in your library" : "Get & play";
        rows.push({ label: short(ep) + (ep.last > ep.episode ? "–" + ep.last : "") + (ep.title ? " · " + ep.title : ""), on, status,
          share: mark && mark.share != null && !on ? mark.share : null, summary: !tv && mark && ep.overview || "",
          run: future || status === "Not in your library" ? null : () => { close(); if (!on) choose(data.title, ep, id); } });
      });
      render(seasons.length > 1 ? "Episodes" : "Episodes · " + seasonName(n), rows);
    }
    season(seasons.includes(current.season) ? current.season : seasons[0]);
  }
  function unavailable() {
    if (!live()) return;
    menu.replaceChild(box, token);
    render("Episodes unavailable", [{ label: "Back to player", run: close }]);
  }
  if (id) api("/api/library/series/" + id + "/episodes").then(draw, unavailable);
  else {
    // Unmatched shows have only the player's own library files, never a catalog Get & play.
    draw({ episodes: local.map(({ file, season, episode }) => {
      const numbers = file.episodes && file.episodes.length ? file.episodes : [episode];
      return { season, episode: Math.min(...numbers), last: Math.max(...numbers), media_ids: [file.media.id],
        position: file.position, duration: file.duration };
    }) });
  }
};
