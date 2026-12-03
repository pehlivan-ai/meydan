// The conversation part: a team's list of conversations and one open thread, live, headless
// (README.md: structure, not skin). Everything a console does with meydan.conversations: the list
// and the thread read and kept live (ticks in place, the agent writing), who on the team is here
// and writing (presence), the desk (takeover, handback), read marks, and the composer with the
// "answered while you wrote" stop. No markup and no skin: `connect()` gives, for each part, the
// attributes and handlers to put on the app's own elements; `spread(element, props)` applies them.
//
//   const c = conversation({ routes: { observe: "/observe", operator: "/operator" }, labels });
//   c.subscribe((change) => draw(c.connect(), change));   // change: list | thread | tick | presence | composer
//   c.start();
//
// Routes are meydan's (observe, operator) where the app mounted them. Texts come from `labels`
// (English when none). The open conversation is the part's, or the app's (`selected`/`onSelect`,
// e.g. the URL).

import { follow } from "../client/live.js";
import { presence as presenceOf } from "../client/presence.js";

/** @typedef {"list" | "thread" | "tick" | "presence" | "composer"} Change what changed, for a partial redraw */
/** @typedef {typeof ENGLISH} Labels every text the part says */
/**
 * @typedef {object} Options
 * @property {{ observe?: string, operator?: string }} [routes] where the app mounted meydan's routes
 * @property {Partial<Labels>} [labels] the app's texts; English when not given
 * @property {() => string | null} [selected] the open conversation is the app's (e.g. the URL)
 * @property {(id: string | null) => void} [onSelect] told when another one is chosen
 * @property {boolean} [stream] false: no live stream, read once
 * @property {typeof fetch} [fetch]
 */
/**
 * @typedef {object} State
 * @property {any[]} rows @property {string | null} open @property {any | null} detail
 * @property {any | null} desk @property {boolean} thinking @property {string} draft
 * @property {string | null} draftSeen @property {string | null} lastSeen
 * @property {{ who: string } | null} stopped @property {"closed" | "notSent" | null} note
 * @property {boolean} sending @property {boolean} signedOut @property {boolean} failed
 */
/** @typedef {{ who: string, name: string | null, writing: boolean }} Here someone on the team here */

export const ENGLISH = {
  conversations: "Conversations",
  message: "Message",
  send: "Send",
  agentWriting: "Writing…",
  writing: (/** @type {string} */ names) => `${names} writing`,
  alsoWriting: (/** @type {string} */ names) => `${names} also writing to them`,
  answered: (/** @type {string} */ who) => `${who} answered while you wrote. Your message wasn't sent.`,
  sendAnyway: "Send anyway",
  dismiss: "Cancel",
  agent: "The agent",
  someone: "Someone on the team",
  closed: "The reply window has closed.",
  notSent: "Not sent, try again.",
};

const NAMES = [
  "conversation.message", "conversation.status", "conversation.turn", "conversation.thinking",
  "conversation.takeover", "conversation.handback", "conversation.read",
  "presence.conversation.join", "presence.conversation.update", "presence.conversation.leave",
];
const UNSENT = new Set(["failed", "dead", "cancelled", "superseded"]);
const IDLE_MS = 5000; // writing -> viewing after the last key

/** @param {Options} options */
export function conversation(options = {}) {
  const routes = { observe: "/observe", operator: "/operator", ...options.routes };
  const labels = { ...ENGLISH, ...options.labels };
  const http = options.fetch ?? globalThis.fetch.bind(globalThis);
  /** @type {Set<(change: Change) => void>} */ const listeners = new Set();
  /** @type {State} */
  const state = {
    rows: [], open: null, detail: null, desk: null, thinking: false,
    draft: "", draftSeen: null, lastSeen: null, stopped: null, note: null, sending: false,
    signedOut: false, failed: false,
  };
  /** @type {Map<string, number>} */ const versions = new Map();
  let loading = false;
  /** @type {any[]} */ let held = [];
  /** @type {ReturnType<typeof setTimeout> | undefined} */ let later;
  /** @type {ReturnType<typeof setTimeout> | undefined} */ let idle;

  const emit = (/** @type {Change} */ change) => listeners.forEach((l) => l(change));
  const selected = () => (options.selected ? options.selected() : state.open);

  const here = presenceOf({
    place: "conversation",
    say: (key, s, connection) =>
      call("POST", `${routes.operator}/conversations/${key}/presence`, { connection, doing: s ? s.doing : "left" }),
    changed: () => emit("presence"),
  });

  /** @returns {Promise<any>} */
  async function call(/** @type {string} */ method, /** @type {string} */ path, /** @type {any} */ body = undefined) {
    const r = await http(path, {
      method,
      credentials: "same-origin",
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (r.status === 401) {
      state.signedOut = true;
      emit("list");
      throw Object.assign(new Error("signed out"), { status: 401 });
    }
    if (!r.ok) {
      const detail = (await r.json().catch(() => ({})))?.detail;
      throw Object.assign(new Error(String(r.status)), { status: r.status, detail });
    }
    return r.status === 204 ? undefined : r.json();
  }

  // --- reading: the list, the open conversation (the watcher's contract) ---------------------
  async function load() {
    loading = true;
    try {
      state.rows = await call("GET", `${routes.observe}/conversations?limit=200`);
      for (const r of state.rows) if (r.version !== undefined) versions.set(r.id, r.version);
      state.failed = false;
      emit("list");
      await show();
    } catch (e) {
      if (/** @type {any} */ (e).status !== 401) state.failed = true;
      emit("list");
    } finally {
      loading = false;
      const waiting = held;
      held = [];
      waiting.forEach(apply); // what changed while reading: only what is newer than what was read
    }
  }

  async function show() {
    const id = selected();
    here.at(id, { doing: id && state.draft.trim() ? "writing" : "viewing" });
    if (!id) {
      state.detail = state.desk = null;
      emit("thread");
      return;
    }
    try {
      const [detail, desk] = await Promise.all([
        call("GET", `${routes.observe}/conversations/${id}`),
        call("GET", `${routes.operator}/conversations/${id}/desk`).catch((e) => {
          if (e.status === 401) throw e;
          return null; // not on the team: no desk, no composer
        }),
      ]);
      if (selected() !== id) return; // chose another meanwhile
      if (detail.version !== undefined) versions.set(id, detail.version);
      state.detail = detail;
      state.desk = desk;
      state.lastSeen = detail.lines.length ? detail.lines[detail.lines.length - 1].id : null;
      emit("thread");
      if (desk) call("POST", `${routes.operator}/conversations/${id}/read`).catch(() => undefined);
    } catch (e) {
      if (/** @type {any} */ (e).status !== 401) {
        state.detail = null;
        state.failed = true;
        emit("thread");
      }
    }
  }

  const soon = (/** @type {() => void} */ what) => {
    clearTimeout(later);
    later = setTimeout(what, 250); // several changes at once (a reply's bubbles) read once
  };

  function newer(/** @type {any} */ e) {
    if (e.version === null || e.version === undefined) return true; // thinking: always news
    if (e.version <= (versions.get(e.key) ?? -1)) return false; // the last read had it
    versions.set(e.key, e.version);
    return true;
  }

  function apply(/** @type {any} */ e) {
    if (here.event(e)) return; // presence: no version
    if (loading) return void held.push(e);
    if (!newer(e)) return;
    const open = e.key === selected();
    switch (e.name) {
      case "conversation.status": {
        const line = open ? state.detail?.lines.find((/** @type {any} */ l) => l.id === e.data.message) : null;
        if (line && !UNSENT.has(e.data.status)) {
          line.status = e.data.status; // in place: nothing to read
          return emit("tick");
        }
        return soon(load);
      }
      case "conversation.thinking":
        if (open && !state.thinking) {
          state.thinking = true;
          emit("thread");
        }
        return;
      case "conversation.turn":
        if (open) state.thinking = false;
        return soon(load);
      case "conversation.message":
        if (open && e.data.direction === "out") state.thinking = false;
        return soon(load);
      case "conversation.takeover":
      case "conversation.handback":
        return open ? soon(show) : undefined;
      case "conversation.read":
        return soon(load);
    }
  }

  // --- acting -----------------------------------------------------------------------------------
  function select(/** @type {string | null} */ id) {
    if (id !== selected()) {
      state.draft = "";
      state.draftSeen = null;
      state.stopped = null;
      state.note = null;
      state.thinking = false;
    }
    if (options.onSelect) options.onSelect(id);
    else state.open = id;
    emit("list");
    void show();
  }

  function type(/** @type {string} */ text) {
    state.draft = text;
    if (!text.trim()) state.draftSeen = null;
    else if (state.draftSeen === null) state.draftSeen = state.lastSeen; // the draft begins here
    const id = selected();
    if (id) {
      here.at(id, { doing: text.trim() ? "writing" : "viewing" });
      clearTimeout(idle);
      if (text.trim()) idle = setTimeout(() => here.at(id, { doing: "viewing" }), IDLE_MS);
    }
    emit("composer");
  }

  async function send(anyway = false) {
    const id = selected();
    const text = state.draft.trim();
    if (!id || !text || state.sending) return;
    state.sending = true;
    state.note = null;
    emit("composer");
    const seen = anyway ? null : state.draftSeen ?? state.lastSeen;
    try {
      await call("POST", `${routes.operator}/conversations/${id}/messages`, seen ? { text, seen } : { text });
      state.draft = "";
      state.draftSeen = null;
      state.stopped = null;
      clearTimeout(idle);
      here.at(id, { doing: "viewing" });
      await show();
    } catch (e) {
      const err = /** @type {any} */ (e);
      if (err.status === 409 && err.detail?.reason === "answered_meanwhile") {
        await show(); // their reply is on screen now; the draft stays
        state.draftSeen = state.lastSeen; // sending again after reading it is the person's choice
        state.stopped = { who: err.detail.author === "agent" ? labels.agent : err.detail.name || labels.someone };
      } else if (err.status === 409) {
        state.note = "closed";
      } else if (err.status !== 401) {
        state.note = "notSent";
      }
    } finally {
      state.sending = false;
      emit("composer");
    }
  }

  async function setTakenOver(/** @type {boolean} */ team) {
    const id = selected();
    if (!id) return;
    await call("POST", `${routes.operator}/conversations/${id}/${team ? "takeover" : "handback"}`, team ? {} : undefined);
    await show();
  }

  // --- the parts' props -------------------------------------------------------------------------
  const others = (/** @type {string} */ id) =>
    here.others(id).map((p) => ({
      who: p.who,
      name: p.name,
      writing: p.states.some((s) => s.doing === "writing"),
    }));
  const names = (/** @type {{name: string | null}[]} */ people) =>
    [...new Set(people.map((p) => p.name || labels.someone))].join(", ");

  function connect() {
    const id = selected();
    const writers = id ? others(id).filter((p) => p.writing) : [];
    const both = Boolean(state.draft.trim()) && writers.length > 0;
    /** @returns {Record<string, any>} */
    const part = (/** @type {string} */ name, /** @type {Record<string, any>} */ more = {}) => ({
      "data-meydan-scope": "conversation", "data-meydan-part": name, ...more,
    });
    return {
      state,
      labels,
      root: () => part("root", { "data-meydan-layout": "list-detail", "data-meydan-show": id ? "detail" : "list" }),
      list: () => part("list", { role: "navigation", "aria-label": labels.conversations }),
      item: (/** @type {any} */ row) => part("item", {
        "aria-current": row.id === id ? "true" : null,
        "data-unread": row.unread ? "" : null,
        "data-state": row.taken_over ? "taken-over" : null,
        onclick: (/** @type {Event} */ e) => { e.preventDefault(); select(row.id); },
      }),
      back: () => part("back", { onclick: (/** @type {Event} */ e) => { e.preventDefault(); select(null); } }),
      here: (/** @type {string | null} */ key = id) => (key ? others(key) : []),
      desk: () => part("desk", { "data-state": state.desk?.taken_over ? "team" : "agent" }),
      switch: () => part("switch", {
        role: "switch",
        "aria-checked": state.desk?.taken_over ? "true" : "false",
        disabled: !state.desk?.may_write,
        // The app asks the person first (its own dialog), then calls takeOver / handBack.
      }),
      thread: () => part("thread", { role: "log", "aria-live": "polite" }),
      lines: () => (state.detail?.lines ?? []).map((/** @type {any} */ line, /** @type {number} */ i, /** @type {any[]} */ all) => ({
        line,
        props: part("message", {
          "data-direction": line.direction,
          "data-author": line.author ?? (line.direction === "in" ? "person" : "agent"),
          "data-kind": line.kind,
          "data-status": line.status ?? null,
          "data-first": i === 0 || all[i - 1].direction !== line.direction ? "" : null,
          "data-line": line.id,
        }),
      })),
      thinking: () => part("thinking", { role: "status", hidden: !state.thinking, textContent: state.thinking ? labels.agentWriting : "" }),
      typing: () => part("typing", {
        role: "status", hidden: !writers.length, textContent: writers.length ? labels.writing(names(writers)) : "",
      }),
      writers: () => writers,
      composer: () => part("composer", {
        hidden: !state.desk?.may_write,
        onsubmit: (/** @type {Event} */ e) => { e.preventDefault(); void send(false); },
      }),
      field: () => part("field", {
        "aria-label": labels.message,
        value: state.draft,
        disabled: !state.desk?.window_open,
        oninput: (/** @type {Event} */ e) => type(/** @type {HTMLTextAreaElement} */ (e.target).value),
        onkeydown: (/** @type {KeyboardEvent} */ e) => {
          if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void send(false); }
        },
      }),
      send: () => part("send", { type: "submit", disabled: state.sending || !state.desk?.window_open, textContent: labels.send }),
      warn: () => part("warn", { role: "status", hidden: !both, textContent: both ? labels.alsoWriting(names(writers)) : "" }),
      stopped: () => part("stopped", { role: "alert", hidden: !state.stopped, textContent: state.stopped ? labels.answered(state.stopped.who) : "" }),
      sendAnyway: () => part("send-anyway", { type: "button", hidden: !state.stopped, textContent: labels.sendAnyway, onclick: () => { state.stopped = null; void send(true); } }),
      dismiss: () => part("dismiss", { type: "button", hidden: !state.stopped, textContent: labels.dismiss, onclick: () => { state.stopped = null; emit("composer"); } }),
      note: () => part("note", {
        hidden: !(state.note || (state.desk && !state.desk.window_open)),
        textContent: state.note === "notSent" ? labels.notSent : state.desk && !state.desk.window_open ? labels.closed : "",
      }),
    };
  }

  let started = false;
  return {
    state,
    connect,
    subscribe(/** @type {(change: Change) => void} */ listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    start() {
      if (started) return;
      started = true;
      if (options.stream === false) void load();
      else follow(`${routes.observe}/stream`, NAMES, { read: () => void load(), event: apply, hello: here.hello });
    },
    select, type, send, refresh: load,
    takeOver: () => setTakenOver(true),
    handBack: () => setTakenOver(false),
  };
}

/**
 * Put a part's props on an element: attributes (null/false removes), `on*` handlers (replaced,
 * never stacked), `value`, `hidden`, `disabled`, `textContent`. Safe to call on every render.
 * @param {HTMLElement} element @param {Record<string, any>} props
 */
export function spread(element, props) {
  for (const [name, value] of Object.entries(props)) {
    if (name.startsWith("on") && typeof value === "function") {
      /** @type {any} */ (element)[name.toLowerCase()] = value;
    } else if (name === "textContent") {
      if (element.textContent !== value) element.textContent = value;
    } else if (name === "value") {
      const field = /** @type {HTMLInputElement} */ (element);
      // Never under the cursor, except clearing it (sent).
      if (field.value !== value && (value === "" || document.activeElement !== field)) field.value = value;
    } else if (name === "hidden" || name === "disabled") {
      /** @type {any} */ (element)[name] = Boolean(value);
    } else if (value === null || value === undefined || value === false) {
      element.removeAttribute(name);
    } else {
      element.setAttribute(name, value === true ? "" : String(value));
    }
  }
}
