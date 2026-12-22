const $ = (s) => document.querySelector(s);
let code = localStorage.getItem("code");
let state = null;
let chosen = Number(new URLSearchParams(location.search).get("drop")) || null;

// Build elements with text only: captions and place names come from strangers.
function el(tag, props = {}, ...kids) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids.filter((k) => k != null && k !== ""));
  return node;
}

function toast(text) {
  $("#toast").textContent = text;
  $("#toast").hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => ($("#toast").hidden = true), 6000);
}

async function api(method, path, body) {
  const form = body instanceof FormData;
  let res;
  try {
    res = await fetch("/api" + path, {
      method,
      headers: { Authorization: "Bearer " + code, ...(body && !form ? { "Content-Type": "application/json" } : {}) },
      body: form ? body : body && JSON.stringify(body),
    });
  } catch {
    throw new Error("Can't reach Cash Drop. Check your connection.");
  }
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) signOut();
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "That didn't work. Check what you entered.");
  return data;
}

// Run an action with its button disabled, and show any error.
async function act(button, fn) {
  if (button) button.disabled = true;
  $("#toast").hidden = true;
  try {
    await fn();
  } catch (e) {
    toast(e.message);
  } finally {
    if (button) button.disabled = false;
  }
}

function onSubmit(id, fn) {
  $(id).addEventListener("submit", (e) => {
    e.preventDefault();
    const form = e.target;
    act(form.querySelector("button"), async () => {
      await fn(new FormData(form));
      form.reset();
      await refresh();
    });
  });
}

function signOut() {
  localStorage.removeItem("code");
  code = null;
  $("#home").hidden = true;
  $("#signin").hidden = false;
  $("#watching").textContent = "";
}

// --- location and alerts ---
const standalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone;
const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

function updateLocation() {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) return reject(new Error("This browser can't share your location."));
    navigator.geolocation.getCurrentPosition(
      (p) => api("PUT", "/location", { lat: p.coords.latitude, lng: p.coords.longitude }).then(resolve, reject),
      () => reject(new Error("Location is off. Allow it for Cash Drop in your phone's settings.")),
      { enableHighAccuracy: false, timeout: 15000, maximumAge: 60000 },
    );
  });
}

async function subscribe() {
  const reg = await navigator.serviceWorker.ready;
  const raw = atob(state.push_key.replace(/-/g, "+").replace(/_/g, "/"));
  const sub = await reg.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: Uint8Array.from(raw, (c) => c.charCodeAt(0)),
  });
  await api("POST", "/push", sub.toJSON());
}

async function turnOnAlerts() {
  if ((await Notification.requestPermission()) !== "granted")
    throw new Error("Notifications are blocked. Allow them for Cash Drop in your phone's settings.");
  await subscribe();
  await api("POST", "/push/test");
  await refresh();
}

// --- drawing ---
function ago(t) {
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} hr ago`;
  return new Date(t * 1000).toLocaleDateString();
}

const safeLink = (url) => (/^https:\/\//.test(url || "") ? url : null);

function when(d) {
  const who = d.username ? `@${d.username} posted ` : "Submitted ";
  return who + ago(d.posted_at || d.detected_at);
}

function drawLatest(d) {
  const box = $("#latest");
  if (!d) {
    const text = state.accounts.length && state.instagram_connected
      ? "No drops yet. You'll get an alert the moment one is found."
      : "No drops yet.";
    box.replaceChildren(el("div", { className: "drop" }, el("p", { className: "where", textContent: text })));
    return;
  }
  const card = el("div", { className: "drop" });
  if (d.status === "analyzing") {
    card.append(el("p", { className: "where", textContent: "Finding this one now" }), el("p", { className: "muted", textContent: when(d) }));
    box.replaceChildren(card);
    return;
  }
  if (d.miles != null) card.append(el("div", { className: "miles" }, String(d.miles), el("small", { textContent: "miles" })));
  const located = d.status === "located";
  const title = located ? d.place || d.address : d.address ? `Somewhere around ${d.address}` : "Location not found";
  card.append(el("p", { className: "where", textContent: title }));
  if (located && d.place) card.append(el("p", { textContent: d.address }));
  card.append(el("p", { className: "muted", textContent: when(d) }));
  if (located) {
    const label = { high: "Strong match", medium: "Likely, not certain", low: "Best guess. Check the video first." }[d.confidence];
    card.append(el("p", { className: "sure" + (d.confidence === "high" ? "" : " unsure"), textContent: label }));
  }
  if (d.spot) card.append(el("p", { textContent: `Look here: ${d.spot}` }));
  if (d.clues) card.append(el("p", { className: "muted", textContent: d.clues }));
  if (d.note) card.append(el("p", { className: "muted", textContent: d.note }));
  const actions = el("div", { className: "actions" });
  if (located) {
    const url = `https://www.google.com/maps/dir/?api=1&destination=${d.lat},${d.lng}`;
    actions.append(el("a", { className: "btn", href: url, target: "_blank", rel: "noopener", textContent: "Directions" }));
  }
  if (safeLink(d.permalink))
    actions.append(el("a", { className: "btn quiet", href: d.permalink, target: "_blank", rel: "noopener", textContent: "Watch video" }));
  if (actions.childNodes.length) card.append(actions);
  box.replaceChildren(card);
}

function drawSetup() {
  const steps = [];
  const step = (text, label, fn) => {
    const box = el("div", {}, el("p", { textContent: text }));
    if (label) {
      const b = el("button", { textContent: label });
      b.onclick = () => act(b, fn);
      box.append(b);
    }
    steps.push(box);
  };
  const canPush = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  // Texts are the main alert; app notifications are the backup when texts aren't in use.
  $("#phone-form").hidden = !state.texts_available || !!state.phone;
  $("#texts-on").hidden = !state.phone;
  $("#texts-on span").textContent = `Texting drops to ${state.phone}`;
  const offerPush = !state.texts_available;
  if (offerPush && !canPush && isIOS && !standalone)
    step("To get alerts on iPhone, tap Share, then Add to Home Screen, and open Cash Drop from there.");
  else if (offerPush && !canPush) step("This browser can't receive alerts. Try Chrome or Safari over https.");
  else if (offerPush && (Notification.permission !== "granted" || !state.devices))
    step("Alerts are off on this phone.", "Turn on alerts", turnOnAlerts);
  if (!state.located_at)
    step("Share your location to see how far each drop is.", "Use my location", async () => {
      await updateLocation();
      await refresh();
    });
  $("#setup").replaceChildren(...steps);
}

function row(title, sub, label, fn) {
  const li = el("li", {}, el("div", {}, title, sub ? el("div", { className: "muted", textContent: sub }) : null));
  if (label) {
    const b = el("button", { className: "quiet", textContent: label });
    b.setAttribute("aria-label", `${label} ${title}`);
    b.onclick = () => act(b, async () => { await fn(); await refresh(); });
    li.append(b);
  }
  return li;
}

function drawOwner() {
  $("#owner").hidden = !state.is_owner;
  if (!state.is_owner) return;
  const n = state.accounts.length;
  $("#ig-note").textContent = !state.instagram_connected
    ? "Instagram isn't connected yet, so nothing is being watched. The setup steps are in the README."
    : n ? `Each account is checked about every ${state.check_seconds} seconds.` : "Add an account to start watching.";
  $("#accounts").replaceChildren(...state.accounts.map((a) =>
    row("@" + a.username, a.error || a.area, "Remove", () => api("DELETE", "/accounts/" + encodeURIComponent(a.username)))));
  $("#people").replaceChildren(...state.people.map((p) =>
    p.is_owner ? row(p.name, "Owner") : row(p.name, "", "Remove", () => api("DELETE", "/people/" + p.id))));
}

function draw() {
  $("#signin").hidden = true;
  $("#home").hidden = false;
  const watching = state.instagram_connected ? state.accounts.length : 0;
  $("#watching").textContent = watching ? `Watching ${watching} account${watching > 1 ? "s" : ""}` : "Not watching yet";
  const main = state.drops.find((d) => d.id === chosen) || state.drops[0];
  drawSetup();
  drawLatest(main);
  const rest = state.drops.filter((d) => d !== main);
  $("#earlier").hidden = !rest.length;
  $("#history").replaceChildren(...rest.map((d) => {
    const name = { located: d.place || d.address, analyzing: "Finding location" }[d.status] || d.address || "Location not found";
    const b = el("button", {}, el("span", {}, name, el("div", { className: "muted", textContent: when(d) })),
      d.miles != null ? el("b", { textContent: `${d.miles} mi` }) : null);
    b.onclick = () => { chosen = d.id; draw(); scrollTo({ top: 0 }); };
    return el("li", {}, b);
  }));
  drawOwner();
}

async function refresh() {
  state = await api("GET", "/state");
  draw();
}

onSubmit("#submit-form", async (data) => { chosen = (await api("POST", "/drops", data)).id; scrollTo({ top: 0 }); });
onSubmit("#phone-form", async (data) => {
  await api("PUT", "/phone", Object.fromEntries(data));
});
$("#stop-texts").onclick = (e) => act(e.target, async () => { await api("DELETE", "/phone"); await refresh(); });
onSubmit("#account-form", (data) => api("POST", "/accounts", Object.fromEntries(data)));
onSubmit("#person-form", async (data) => {
  const { code: fresh } = await api("POST", "/people", Object.fromEntries(data));
  $("#new-code").textContent = `Send ${data.get("name")} this code. It's shown only once: ${fresh}`;
  $("#new-code").hidden = false;
});
$("#signin-form").addEventListener("submit", (e) => {
  e.preventDefault();
  act(e.target.querySelector("button"), async () => {
    code = new FormData(e.target).get("code").trim();
    await refresh();
    localStorage.setItem("code", code);
    e.target.reset();
  });
});
$("#signout").onclick = signOut;

async function wake() {
  if (!code || document.hidden) return;
  try {
    await refresh();
    // Keep "how far" accurate: the phone only reports its position while the app is open.
    if (state.located_at) { await updateLocation(); await refresh(); }
    if (window.Notification?.permission === "granted" && "PushManager" in window) await subscribe();
  } catch (e) {
    toast(e.message);
  }
}
document.addEventListener("visibilitychange", wake);
setInterval(() => { if (code && !document.hidden) refresh().catch(() => {}); }, 5000);

navigator.serviceWorker?.register("/sw.js");
navigator.serviceWorker?.addEventListener("message", (e) => { chosen = e.data.drop; refresh().catch(() => {}); });
if (code) wake(); else signOut();
