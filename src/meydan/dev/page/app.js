// meydan dev: the conversation as the person sees it (left) and the console (right).
// Polls the timeline; each side redraws only when its data changes.
"use strict";

const base = location.pathname.replace(/\/$/, "");
const $ = (sel) => document.querySelector(sel);
// Who you are: ?as=<fictional number> opens that actor (a link to a conversation), else the last.
const asked = new URLSearchParams(location.search).get("as");
let me = /^\+120255501\d{2}$/.test(asked || "") ? asked : localStorage.getItem("meydan-dev-actor");
if (me) localStorage.setItem("meydan-dev-actor", me);
let last = { messages: "", events: "" };
let data = null;

// --- Small helpers ------------------------------------------------------------------------
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
const ms = (t) => (t ? new Date(t).getTime() : 0);
const hhmm = (t) =>
  new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
const hhmmss = (t) => new Date(t).toLocaleTimeString([], { hour12: false });
function span(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
  return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
}
function pretty(address) {
  const m = address && address.match(/^\+1(\d{3})(\d{3})(\d{4})$/);
  return m ? `+1 ${m[1]} ${m[2]} ${m[3]}` : address || "…";
}

// What a hold says (meydan.timing writes "kind, until 12:00:00: reason"; others free text).
function readHold(text) {
  if (!text) return null;
  if (text === "new") return { kind: "deciding", why: "" };
  if (text.startsWith("new message came: ")) {  // meydan.timing.NEWER: a newer one decides
    return { kind: "new message came", why: text.slice("new message came: ".length) };
  }
  const m = text.match(/^([\w.]+)(?:, until [\d:]+)?: ([\s\S]*)$/);
  return m ? { kind: m[1], why: m[2] } : { kind: text, why: "" };
}
function readFollowUp(text) {
  const m = (text || "").match(/^follow up \(([\w.]+)\): ([\s\S]*)$/);
  return m ? { kind: m[1], why: m[2] } : { kind: "", why: text || "" };
}
// --- The conversation ---------------------------------------------------------------------
// "typing…" as the person sees it: from when the channel last showed it (the runtime refreshes it
// on slow turns) until a bubble is sent, the turn ends without one, or the channel drops it
// (WhatsApp: after 25 s).
function isTyping(d) {
  const since = ms(d.typing_at);
  if (!since) return false;
  let sent = 0, ended = 0;
  for (const m of d.messages) if (m.from === "agent") sent = Math.max(sent, ms(m.at));
  for (const e of d.events) {
    if (e.kind === "turn" && e.status !== "replied") ended = Math.max(ended, ms(e.finished));
  }
  if (sent >= since || ended >= since) return false;
  return (ms(d.now) - since) / 1000 < 25;
}

function drawChat(d) {
  const typing = isTyping(d);
  const status = $("[data-status]");
  status.textContent = typing ? "typing…" : "online";
  status.classList.toggle("is-typing", typing);
  const sig = JSON.stringify(d.messages) + typing;
  if (sig === last.messages) return;
  last.messages = sig;

  const list = $("[data-messages]");
  const atEnd = list.scrollTop + list.clientHeight >= list.scrollHeight - 40;
  list.replaceChildren();
  if (!d.messages.length) {
    list.append(el("li", "empty", "Write as a person would. Pieces, typos and pauses are welcome."));
  }
  let prev = null;
  for (const m of d.messages) {
    const mine = m.from === "person";
    const text = m.text;
    const li = el("li", `msg ${mine ? "me" : "them"}`);
    if (prev !== m.from) li.classList.add("first-of-run");
    if (m.status === "failed" || m.status === "dead") li.classList.add("failed");
    if (m.card) li.append(...drawn(m.card));
    if (text || !m.card) li.append(document.createTextNode(text || (m.kind !== "text" ? `[${m.kind}]` : "")));
    const meta = el("span", "msg-meta", hhmm(m.shown || m.at));  // the app's clock, as it was
    if (mine) meta.append(el("span", `tick${m.seen ? " read" : ""}`, "✓✓"));
    else if (m.status !== "sent" && m.status !== "read" && m.status !== "delivered") {
      meta.append(document.createTextNode(` · ${m.status}`));
    }
    li.append(meta);
    if (m.card && m.card.type === "link" && m.card.url) li.append(cta(m.card));
    list.append(li);
    if (m.buttons && m.buttons.length) {  // what they can tap, as WhatsApp shows it
      const row = el("li", "choices");
      for (const b of m.buttons) {
        const tap = el("button", null, b.title);
        tap.type = "button";
        tap.addEventListener("click", () => send(b.title, { id: b.id, reply_to: m.id }));
        row.append(tap);
      }
      list.append(row);
    }
    prev = m.from;
  }
  if (typing) {
    const t = el("li", "msg them typing");
    t.setAttribute("aria-label", "typing");
    t.append(el("i"), el("i"), el("i"));
    list.append(t);
  }
  if (atEnd) list.scrollTop = list.scrollHeight;
}

// What a message shows beyond its text, as WhatsApp draws it (timeline.card): above the text a
// touchpoint's or template's name, a picture, a pin or a contact card; a link's button below.
function drawn(c) {
  const out = [];
  const tags = el("div", "card-tags");
  if (c.touchpoint) tags.append(el("span", "chip", `touchpoint ${c.touchpoint}`));
  if (c.type === "template") tags.append(el("span", "chip is-wait", `template ${c.template}`));
  if (tags.childNodes.length) out.push(tags);
  if (c.type === "image" && c.media) {
    const img = el("img", "card-image");
    img.src = `${base}/media/${encodeURIComponent(c.media)}`;
    img.alt = "";
    out.push(img);
  }
  if (c.type === "location") {
    const box = el("a", "card-box");
    box.href = `https://www.openstreetmap.org/?mlat=${c.lat}&mlon=${c.lng}#map=17/${c.lat}/${c.lng}`;
    box.target = "_blank";
    box.rel = "noopener";
    box.append(el("strong", null, `📍 ${c.place || "Location"}`));
    if (c.address) box.append(el("span", null, c.address));
    out.push(box);
  }
  if (c.type === "contact") {
    const box = el("div", "card-box");
    box.append(el("strong", null, `👤 ${c.name || ""}`), el("span", null, c.phone || ""));
    const about = [c.title, c.org].filter(Boolean).join(" · ");
    if (about) box.append(el("span", null, about));
    out.push(box);
  }
  if (c.type === "template") {
    const params = Object.entries(c.params || {}).map(([k, v]) => `${k}: ${v}`);
    if (params.length) out.push(el("div", "card-params", params.join("\n")));
  }
  return out;
}
function cta(c) {
  const a = el("a", "card-cta", `↗ ${c.label}`);
  a.href = c.url;
  a.target = "_blank";
  a.rel = "noopener";
  a.title = c.url;
  return a;
}

// --- The console --------------------------------------------------------------------------
function waits(d) {
  const out = [];
  const open = d.events.filter((e) => e.kind === "message" && !e.answered);
  if (open.length) {
    const latest = open[open.length - 1];  // the latest message's hold decides
    const hold = readHold(latest.hold);
    out.push({ label: "Reply", kind: hold ? hold.kind : "", at: latest.until, why: hold ? hold.why : "" });
  }
  if (d.follow_up) {
    const f = readFollowUp(d.follow_up.why);
    out.push({ label: "Follow-up", kind: f.kind, at: d.follow_up.at, why: f.why });
  }
  return out;
}

function drawWaits(d) {
  const list = $("[data-waits]");
  list.replaceChildren();
  const items = waits(d);
  if (!items.length) list.append(el("li", "wait none", "Nothing waits."));
  for (const w of items) {
    const li = el("li", "wait");
    const top = el("div", "wait-top");
    top.append(el("strong", null, w.label));
    if (w.kind) top.append(el("span", "chip is-wait", w.kind));
    const left = w.at ? (ms(w.at) - ms(d.now)) / 1000 : 0;
    const ahead = d.app ? d.app.ahead_s * 1000 : 0;  // a wait shown on the app's clock
    const shown = w.at ? new Date(ms(w.at) + ahead) : null;
    const when = !w.at ? "deciding…" : left > 0 ? `${hhmmss(shown)} · in ${span(left)}` : "now";
    top.append(el("span", "wait-when", when));
    li.append(top);
    if (w.why) li.append(el("span", "wait-why", w.why));
    list.append(li);
  }
  for (const b of document.querySelectorAll("[data-skip]")) b.disabled = !items.length;
}

function drawEvents(d) {
  const sig = JSON.stringify(d.events);
  if (sig === last.events) return;
  last.events = sig;
  const list = $("[data-events]");
  const atEnd = list.scrollTop + list.clientHeight >= list.scrollHeight - 40;
  list.replaceChildren();
  if (!d.events.length) list.append(el("li", "event", "Nothing yet."));
  for (const e of d.events) {
    const li = el("li", "event");
    li.append(el("time", null, hhmmss(e.shown || e.at)));
    const head = el("div", "event-head");
    if (e.kind === "message") {
      head.append(el("span", "chip", "message"), el("span", "event-text", `“${e.text || ""}”`));
      li.append(head);
      const hold = readHold(e.hold);
      if (hold) {
        const why = el("div", "event-why");
        why.append(el("span", `chip ${hold.kind === "send" ? "is-send" : "is-wait"}`, hold.kind), " ");
        if (e.until && hold.kind !== "send") why.append(el("span", "num", `until ${hhmmss(e.until)} · `));
        why.append(hold.why);
        li.append(why);
      }
    } else if (e.kind === "quiet") {
      head.append(el("span", "chip is-wait", "stayed quiet"));
      if (e.next) head.append(el("span", "num", `looks again ${hhmm(new Date(ms(e.next) + (d.app ? d.app.ahead_s * 1000 : 0)))}`));
      li.append(head);
      if (e.why) li.append(el("div", "event-why", e.why));
    } else if (e.kind === "unsent") {
      head.append(el("span", "chip is-superseded", "not sent"), el("span", "event-text", e.text));
      li.append(head);
      li.append(el("div", "event-why", "They wrote again first: the next turn is told what this was."));
    } else {
      const name = e.follow_up ? "follow-up" : "turn";
      head.append(el("span", `chip is-${e.status}`, `${name} ${e.status}`));
      const bits = [`${e.seconds.toFixed(1)}s`];
      if (e.replies) bits.push(`${e.replies} ${e.replies === 1 ? "bubble" : "bubbles"}`);
      if (e.cost != null) bits.push(`$${e.cost.toFixed(4)}`);
      if (e.actions && e.actions.length) bits.push(`did: ${e.actions.join(", ")}`);
      head.append(el("span", "num", bits.join(" · ")));
      li.append(head);
      if (e.error) li.append(el("div", "event-why", e.error));
    }
    list.append(li);
  }
  if (atEnd) list.scrollTop = list.scrollHeight;
}

// The app's clock, when it was moved ahead: the time the agent reads.
function drawAppTime(d) {
  const tag = $("[data-app-time]");
  const app = d.app;
  tag.hidden = !app || app.ahead_s < 1;
  if (!tag.hidden) tag.textContent = `App time ${hhmm(app.now)} · ${span(app.ahead_s)} ahead`;
}

// --- Wiring -------------------------------------------------------------------------------
async function newActor() {
  const r = await fetch(`${base}/actors`, { method: "POST" });
  me = (await r.json()).address;
  localStorage.setItem("meydan-dev-actor", me);
  last = { messages: "", events: "" };
  $("[data-actor]").textContent = pretty(me);
}

async function poll() {
  try {
    if (me) {
      const r = await fetch(`${base}/timeline?sender=${encodeURIComponent(me)}`);
      if (r.ok) {
        data = await r.json();
        drawChat(data);
        drawWaits(data);
        drawEvents(data);
        drawAppTime(data);
      }
    }
  } finally {
    setTimeout(poll, 700);
  }
}

// A message from the synthetic actor: typed, or a button tapped (`tapped`: what it sends back).
async function send(text, tapped = null) {
  await fetch(`${base}/messages`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(tapped ? { from: me, text, tapped } : { from: me, text }),
  });
}

$("[data-composer]").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const input = ev.target.elements.text;
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  await send(text);
});

for (const b of document.querySelectorAll("[data-skip]")) {
  b.addEventListener("click", async () => {
    const seconds = b.dataset.skip === "now" ? null : Number(b.dataset.skip);
    await fetch(`${base}/skip`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ from: me, seconds }),
    });
  });
}

for (const t of document.querySelectorAll("[data-tab]")) {
  t.addEventListener("click", () => {
    $(".split").dataset.view = t.dataset.tab;
    for (const o of document.querySelectorAll("[data-tab]")) o.setAttribute("aria-pressed", String(o === t));
  });
}

$("[data-new-actor]").addEventListener("click", newActor);
(me ? Promise.resolve() : newActor()).then(() => {
  $("[data-actor]").textContent = pretty(me);
  poll();
});
