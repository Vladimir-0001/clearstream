// Settings → Connectors (day 29; docs/SECURITY.md "Day 29: connectors"), the administrator's keys for outside
// services: TMDB, Fanart.tv and MediUX for artwork, OpenSubtitles for subtitles. app.js imports this file only for the
// administrator, so a member's page never loads it (and its API answers members 403).
// Keys are write-only: the server answers whether a field is set and a key's last four characters, never a value, and
// a field typed here is sent once and the box emptied.
const SAID = {
  not_set: "Add its key first.",
  rejected: "The service refused this key or sign-in.",
  rate_limited: "The service asked us to slow down. Try again in a minute.",
  timeout: "The service didn’t answer in time.",
  unreachable: "Couldn’t reach the service.",
  upstream_error: "The service had a problem. Try again later.",
};
const said = (result) => (result ? (result.ok ? "Working." : SAID[result.error] ?? "Not working.") : "");
// Its own few rules, as a constructed sheet (allowed by the CSP's style-src 'self'), so styles.css carries none.
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`.connector{border-top:1px solid rgba(255,255,255,.08);padding:14px 0 6px}.connector:first-child{border:0;padding-top:4px}
.connector>p{margin:2px 0 8px}.connector-field{display:flex;gap:8px;align-items:flex-end;margin:0 0 8px}
.connector-field .field{flex:1;margin:0}.connector [role=status]{display:inline;margin-left:10px}
.cx-head{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:baseline}.cx-head [role=status]{margin:0}
.cx-state::before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:var(--text-dim,#777)}
.cx-ok::before{background:var(--success)}.cx-look::before{background:var(--warning)}.cx-bad::before{background:var(--danger)}
.cx-actions{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0}.cx-manual code{display:block;overflow-x:auto;white-space:pre;padding:8px;margin:4px 0;border-radius:6px;background:rgba(255,255,255,.06);font-size:.8125rem}
.cx-access{border-top:1px solid rgba(255,255,255,.08);margin-top:14px;padding-top:14px}.cx-access h4{margin:0 0 4px;font-size:var(--fs-md)}
.connector summary{cursor:pointer;margin:6px 0}.connector .check{margin:4px 0}.connector a{color:var(--accent)}`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the plain layout */ }

function keysPanel({ h, api, panel, toast }) {
  const box = h("div", { class: "connector-list" }, h("div", { class: "sk sk-line sk-mid" }));
  const draw = (list) => box.replaceChildren(...list.map((c) => {
    const status = h("p", { class: "muted small", role: "status" }, said(c.test));
    const send = async (json, words) => {
      try {
        draw((await api(`/api/admin/connectors/${c.name}`, { method: "PUT", json })).connectors);
        toast(words, "success");
      } catch (ex) {
        toast(ex.message, "error");
      }
    };
    const on = h("input", { type: "checkbox", checked: c.enabled,
      onchange: () => send({ enabled: on.checked }, `${c.label} ${on.checked ? "on" : "off"}.`) });
    const fields = c.fields.map((f) => {
      const input = h("input", { type: f.name === "username" ? "text" : "password", autocomplete: "off", spellcheck: "false",
        placeholder: f.set ? `Set ••••${f.last4}` : "Not set", "aria-label": `${c.label} ${f.label}` });
      const save = () => {
        const value = input.value.trim();
        input.value = "";
        if (value) send({ fields: { [f.name]: value } }, `${c.label} ${f.label.toLowerCase()} saved.`);
      };
      input.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); });
      return h("div", { class: "connector-field" },
        h("label", { class: "field" }, h("span", {}, f.label), input),
        h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: save }, f.set ? "Replace" : "Save"),
        f.set ? h("button", { class: "btn btn-quiet btn-sm", type: "button",
          onclick: () => send({ fields: { [f.name]: null } }, `${c.label} ${f.label.toLowerCase()} cleared.`) }, "Clear") : null);
    });
    const test = h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: async () => {
      test.disabled = true;
      status.textContent = "Testing…";
      try {
        status.textContent = said(await api(`/api/admin/connectors/${c.name}/test`, { method: "POST" }));
      } catch (ex) {
        status.textContent = ex.message;
      }
      test.disabled = false;
    } }, "Test");
    return h("section", { class: "connector", "aria-label": c.label },
      h("label", { class: "check" }, on, h("strong", {}, c.label)),
      h("p", { class: "muted small" }, c.use),
      ...fields, test, status);
  }));
  api("/api/admin/connectors").then((d) => draw(d.connectors),
    () => box.replaceChildren(h("p", { class: "muted small" }, "Connectors are unavailable right now.")));
  return panel("plug", "Connectors",
    h("p", { class: "muted small" }, "Keys stay on your NAS. This page never shows them, only whether each is set."), box);
}

// Day 31 (docs/CONNECTORS.md): the ways in (Cloudflare Tunnel, Tailscale) and the VPN downloads use. The owner: "both of
// thoes should be one click connectors ... not everyone will be using mulvad". A set-up made outside Clearstream is
// shown as such and left alone. Without the host helper, Connect shows the one command to run instead.
const DOT = { connected: "ok", outside: "ok", starting: "look", unconfigured: "look", degraded: "bad" };
const TESTED = {
  rejected: "The provider refused these details.",
  settings: "The VPN couldn’t use these details. Check each one.",
  no_answer: "No answer from the VPN within 90 seconds. Check the key and the server.",
  start_failed: "The test couldn’t start on your server.",
  same_key: "This is the key your VPN uses now. Use another device key from your provider.",
  key_unchecked: "Couldn’t check that this key isn’t the one in use, so it wasn’t tested.",
  no_candidate: "Save the set-up again, then test it.",
  stale: "The test stopped without an answer. Try again.",
};
const HOW = {
  cloudflare: ["Tunnel token", "In Cloudflare: Networks → Tunnels → Create a tunnel, copy the token from its install command, and add a public hostname for http://app:8000.", "https://one.dash.cloudflare.com/"],
  tailscale: ["Auth key", "Make an auth key in Tailscale’s admin console, under Settings → Keys.", "https://login.tailscale.com/admin/settings/keys"],
};
const NAMES = { cloudflare: "Cloudflare Tunnel", tailscale: "Tailscale", vpn: "VPN for downloads" };

function accessPanel({ h, api, toast }) {
  const box = h("div", { class: "connector-list" }, h("div", { class: "sk sk-line sk-mid" }));
  const manual = {}; // card -> the command to run by hand, after a press with no helper
  let data, timer, ask = "", form;
  const btn = (words, onclick, primary, disabled) =>
    h("button", { class: `btn ${primary ? "btn-primary" : "btn-secondary"} btn-sm`, type: "button", onclick, disabled }, words);
  const send = async (card, path, json, words, method = "POST") => {
    try {
      const d = await api(`/api/admin/access${path}`, { method, json });
      manual[card] = d.manual || "";
      ask = card === "vpn" ? d.confirm || "" : ask;
      draw({ ...data, ...d });
      if (!d.confirm) toast(d.manual ? "Run the command shown on your server." : words, "success");
      return true;
    } catch (ex) {
      toast(ex.message, "error");
      return false;
    }
  };
  const secret = (card, label, set, json, words) => {
    const input = h("input", { type: "password", autocomplete: "off", spellcheck: "false", placeholder: set ? "•••• set" : "Not set", "aria-label": label });
    const save = () => {
      const value = input.value.trim();
      input.value = "";
      if (value) send(card, `/${card}`, json(value), words, "PUT");
    };
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); });
    return h("div", { class: "connector-field" }, h("label", { class: "field" }, h("span", {}, label), input), btn(set ? "Replace" : "Save", save));
  };
  const runThis = (card) => manual[card] ? h("div", { class: "cx-manual" },
    h("p", { class: "muted small" }, "The host helper here can’t start it. Run this in Clearstream’s folder:"), h("code", {}, manual[card]),
    btn("Copy", () => navigator.clipboard?.writeText(manual[card]).then(() => toast("Copied.", "success")))) : null;
  const head = (c) => h("div", { class: "cx-head" }, h("strong", {}, NAMES[c.name]),
    h("p", { class: `muted small cx-state cx-${DOT[c.state] ?? "off"}`, role: "status" }, c.words));
  const link = (url, words = url) => h("a", { href: url, target: "_blank", rel: "noopener" }, words);
  const left = () => h("p", { class: "muted small" }, "Clearstream shows it and leaves it as it is.");

  const door = (c) => {
    const cf = c.name === "cloudflare", [label, how, url] = HOW[c.name], has = cf ? c.token_set : c.key_set;
    if (c.outside) return [head(c), c.address ? h("p", { class: "small" }, link(c.address)) : null, left()];
    const reach = h("select", { onchange: () => send("tailscale", "/tailscale", { public: reach.value === "1" }, reach.value === "1" ? "Open to anyone with the link." : "Your tailnet only.", "PUT") },
      h("option", { value: "0", selected: !c.public }, "Your tailnet only (recommended)"), h("option", { value: "1", selected: c.public }, "Anyone with the link (Funnel; your tailnet must allow it)"));
    return [head(c), c.address ? h("p", { class: "small" }, link(c.address)) : null,
      h("p", { class: "muted small" }, how, " ", link(url, "Open")),
      secret(c.name, label, has, (v) => (cf ? { token: v } : { authkey: v }), `${label} saved.`),
      cf ? null : h("label", { class: "field" }, h("span", {}, "Who can open it"), reach),
      // Only the buttons the card offers: never a second tunnel beside one set up outside, or one it can't see.
      h("div", { class: "cx-actions" }, c.actions.includes("connect") ? btn("Connect", () => send(c.name, `/${c.name}/connect`, undefined, "Connecting…"), true, !has) : null,
        c.actions.includes("disconnect") ? btn("Disconnect", () => send(c.name, `/${c.name}/disconnect`, undefined, `${NAMES[c.name]} off.`)) : null),
      runThis(c.name)];
  };

  // The VPN form is built once and kept across redraws, so a status refresh never empties what is being typed.
  const vpnForm = () => {
    const fields = h("div", {}), extra = h("div", {});
    const pick = h("select", { "aria-label": "VPN provider" }, h("option", { value: "" }, "Choose your provider…"),
      ...data.providers.map((p) => h("option", { value: p.id }, p.label)), h("option", { value: "custom" }, "Another provider: upload a WireGuard .conf"));
    const kind = h("select", { "aria-label": "Connection type" });
    const countries = h("input", { type: "text", placeholder: "Any", autocomplete: "off" });
    const forward = h("input", { type: "checkbox" }), ports = h("input", { type: "text", inputmode: "numeric", placeholder: "e.g. 51234", autocomplete: "off" });
    const file = h("input", { type: "file", accept: ".conf,text/plain" });
    const inputs = {};
    const field = (label, el) => h("label", { class: "field" }, h("span", {}, label), el);
    const fill = () => {
      const p = data.providers.find((x) => x.id === pick.value), custom = pick.value === "custom";
      if (p && kind.dataset.p !== p.id) {
        kind.replaceChildren(...p.types.map((t) => h("option", { value: t }, t === "wireguard" ? "WireGuard" : "OpenVPN")));
        kind.dataset.p = p.id;
      }
      for (const k of Object.keys(inputs)) delete inputs[k];
      fields.replaceChildren(...(p ? [p.types.length > 1 ? field("Connection", kind) : null,
        ...p.fields[kind.value || p.types[0]].map((f) => field(data.labels[f] + (f === "preshared_key" ? " (if you have one)" : ""),
          inputs[f] = h("input", { type: f === "user" || f === "addresses" ? "text" : "password", autocomplete: "off", spellcheck: "false" }))),
        field("Countries (optional)", countries)] : custom ? [field("WireGuard .conf from your provider", file)] : []).filter(Boolean)); // replaceChildren prints null
      const fw = custom ? "static" : p?.forwarding;
      extra.replaceChildren(...(!p && !custom ? [] : fw ? [h("label", { class: "check" }, forward, h("span", {}, "Forward a port (more peers, faster downloads)")),
        fw === "static" ? field("Forwarded port, from your provider’s account", ports) : null]
        : [h("p", { class: "muted small" }, "This provider can’t forward a port, so fewer people can reach your server and some downloads start slower. Everything still works.")]).filter(Boolean));
    };
    pick.addEventListener("change", fill);
    kind.addEventListener("change", fill);
    const save = async () => {
      const body = { countries: countries.value, forward: forward.checked, ports: ports.value };
      if (pick.value === "custom") {
        if (!file.files[0]) return toast("Choose the .conf file first.", "error");
        body.wireguard_conf = await file.files[0].text();
      } else Object.assign(body, { provider: pick.value, type: kind.value, fields: Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value.trim()])) });
      if (await send("vpn", "/vpn", body, "Saved. Test it before switching.", "PUT")) Object.values(inputs).forEach((el) => { el.value = ""; }); // kept on a refusal
    };
    return h("div", {}, field("Provider", pick), fields, extra, h("div", { class: "cx-actions" }, btn("Save", save)));
  };

  const vpn = (c) => {
    const t = c.test, cand = c.candidate, working = c.outside || c.state === "connected";
    form ??= h("details", {}, h("summary", {}), vpnForm()); // kept, so it stays open across redraws
    form.open ||= !working;
    form.firstChild.textContent = working ? "Use a different VPN" : "Your VPN provider";
    const result = t?.running ? "Testing… this takes up to 2 minutes."
      : t ? (t.ok ? `Working: it connects from ${t.country}. ` + (t.forwarded_port ? `Forwarded port ${t.forwarded_port}.` : "No forwarded port, so fewer peers.") : TESTED[t.error] ?? "Not working.") : "";
    return [head(c), c.outside ? left() : null,
      form,
      cand ? h("div", {}, h("p", { class: "small" }, `Saved: ${cand.label}.${c.can_switch ? " Nothing changes until you switch." : ""}`),
        c.same_key ? h("p", { class: "muted small" }, "This is the key your VPN uses now. Use another device key from your provider to test.")
          : c.key_unchecked && !(c.off && !c.outside) ? h("p", { class: "muted small" }, TESTED.key_unchecked) : null,
        h("p", { class: "muted small", role: "status" }, result),
        c.can_switch ? h("p", { class: ask ? "small" : "muted small" }, ask || c.restarts) : null, // what Switch restarts, before the press
        // Test and Switch only where the server says they're safe: with the helper, never the live key, never an outside VPN.
        (c.can_test || c.can_switch) && !(c.off && !c.outside) ? null : h("p", { class: "muted small" }, c.outside ? "Clearstream won’t switch a VPN set up outside it."
          : c.off || "Testing and switching need the host helper on this server (docs/CONNECTORS.md)."), // c.off: the helper's VPN switch is off
        h("div", { class: "cx-actions" }, c.can_test ? btn("Test connection", () => send("vpn", "/vpn/test", undefined, "Testing…"), false, t?.running) : null,
          !c.can_switch ? null : ask ? [btn("Switch anyway", () => { ask = ""; send("vpn", "/vpn/apply", { confirm: true }, "Switching the VPN…"); }, true), btn("Cancel", () => { ask = ""; draw(data); })]
            : btn(`Switch to ${cand.label}`, () => send("vpn", "/vpn/apply", {}, "Switching the VPN…"), true, !c.switch_ready))) : null];
  };

  const draw = (d) => {
    data = d;
    box.replaceChildren(...d.cards.map((c) => h("section", { class: "connector", "aria-label": NAMES[c.name] }, ...(c.name === "vpn" ? vpn(c) : door(c)))));
    clearTimeout(timer);
    if (d.cards.some((c) => c.state === "starting" || c.test?.running)) timer = setTimeout(() => box.isConnected && load(), 3000);
  };
  const load = () => api("/api/admin/access").then((d) => draw({ ...data, ...d }))
    .catch(() => box.replaceChildren(h("p", { class: "muted small" }, "Ways in are unavailable right now.")));
  load();
  return h("div", { class: "cx-access", role: "group", "aria-label": "Ways in & VPN" }, h("h4", {}, "Ways in & VPN"),
    h("p", { class: "muted small" }, "How you reach Clearstream from outside, and the VPN downloads go through."), box);
}

// One Connectors panel: the services' keys, then the ways in and the VPN.
export default function connectorsPanel(kit) {
  const all = keysPanel(kit);
  all.append(accessPanel(kit));
  return all;
}
