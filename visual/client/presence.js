// Who is at a place now, and where this tab is (meydan.live presence, docs/live.md#presence).
//
// The stream is this browser's presence connection: `ready` says {connection, you, present}, then
// presence.<place>.join | update | leave arrive as events. This keeps who is at each key of one
// place, and says where this tab is only when it changes (never on a timer): entering a key, its
// state changing (started typing), leaving. A hidden tab says it left and says it again when seen;
// a new connection (a reconnect, another tab took the stream) says it again.
//
// How it is said is the app's: `say(key, state, connection)` calls the app's own route (state null:
// left). Pair it with `follow` from ./live.js: pass `hello` and `event` through.
//
//   const here = presence({ place: "order", say: (key, state, connection) => fetch(...), changed: draw });
//   follow("/stream", ["presence.order.join", "presence.order.update", "presence.order.leave"],
//          { read, event: (e) => here.event(e) || apply(e), hello: here.hello });
//   here.at(ref, { doing: "viewing" });

/** @typedef {{ place: string, key: string, who: string, name: string | null, connection: string, state: Record<string, any>, since: string }} Member */
/** @typedef {{ who: string, name: string | null, states: Record<string, any>[] }} Person */

/**
 * @param {{
 *   place: string,
 *   say: (key: string, state: Record<string, any> | null, connection: string) => unknown,
 *   changed?: () => void,
 * }} options
 */
export function presence({ place, say, changed }) {
  /** @type {{ connection: string, you: string } | null} */ let me = null;
  /** @type {Map<string, Map<string, Member>>} */ const here = new Map(); // key -> connection -> member
  /** @type {{ key: string, state: Record<string, any> } | null} */ let want = null; // where this tab is
  /** @type {{ key: string, state: string } | null} */ let said = null; // what the server last heard

  const tell = (/** @type {string} */ key, /** @type {Record<string, any> | null} */ state) => {
    if (!me) return;
    const text = state === null ? null : JSON.stringify(state);
    if (text !== null && said && said.key === key && said.state === text) return; // no change
    said = text === null ? null : { key, state: text };
    try {
      void Promise.resolve(say(key, state, me.connection)).catch(() => undefined);
    } catch {
      // timeliness only: the next change says it again
    }
  };

  const put = (/** @type {Member} */ m) => {
    const at = here.get(m.key) ?? new Map();
    at.set(m.connection, m);
    here.set(m.key, at);
  };

  /** The stream's `ready` data (from `follow`'s `hello`). @param {Record<string, any>} data */
  function hello(data) {
    me = data.connection && data.you ? { connection: data.connection, you: data.you } : null;
    here.clear();
    for (const m of /** @type {Member[]} */ (data.present ?? [])) if (m.place === place) put(m);
    said = null; // a new connection: say again where this tab is
    if (want && !document.hidden) tell(want.key, want.state);
    changed?.();
  }

  /** A live event: true when it was this place's presence (and is applied). @param {{ name: string, data: any }} e */
  function event(e) {
    if (!e.name.startsWith(`presence.${place}.`)) return false;
    const m = /** @type {Member} */ (e.data);
    if (e.name.endsWith(".leave")) here.get(m.key)?.delete(m.connection);
    else put(m);
    changed?.();
    return true;
  }

  /** This tab is at `key` with `state` (null key: nowhere). Said only when it changes. */
  function at(/** @type {string | null} */ key, /** @type {Record<string, any>} */ state = {}) {
    if (said && said.key !== key) tell(said.key, null);
    want = key === null ? null : { key, state };
    if (want && !document.hidden) tell(want.key, want.state);
  }

  /** Who else is at `key`: one entry per person (several tabs or devices are one), you left out. */
  function others(/** @type {string} */ key) {
    /** @type {Map<string, Person>} */ const by = new Map();
    for (const m of here.get(key)?.values() ?? []) {
      if (m.who === me?.you) continue;
      const p = by.get(m.who) ?? { who: m.who, name: m.name, states: [] };
      p.states.push(m.state);
      by.set(m.who, p);
    }
    return [...by.values()];
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      if (said) tell(said.key, null); // a hidden tab isn't looking (where it was is kept)
    } else if (want) tell(want.key, want.state);
  });
  window.addEventListener("pagehide", () => {
    if (said) tell(said.key, null);
  });

  return { hello, event, at, others, keys: () => [...here.keys()], you: () => me?.you ?? null };
}
