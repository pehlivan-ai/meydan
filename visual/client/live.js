// One live stream per browser, none in a hidden tab (meydan.live, docs/live.md "A page in a
// browser"). Over HTTP/1.1 a browser opens at most six connections to a host, across all tabs: a
// stream in every tab would leave the other requests waiting. So one tab (the one holding a Web
// Lock) holds the stream and passes each event to the other tabs (BroadcastChannel). When it
// closes, the browser gives the lock to the next tab waiting, which opens the stream again.
//
// The page's side is two calls: `read()` (load the state again) and `event(e)` (apply one change,
// newer than what it read: the watcher's contract). `read` is called when the state may have
// changed unseen: on start, on the stream's "ready" and "reset", when the tab is seen again, and
// once when there is no stream (401, 503 while live is off): then the page works as without live,
// read once and offer to refresh.
//
// A hidden tab neither holds the stream nor applies events: what it would read again is a read
// nobody made (reads may be audited). Seen again, it reads.
//
// `hello(data)`: the stream's `ready` data (with presence: {connection, you, present}), given to
// every tab: the leader's when it connects, and a tab that comes later asks the leader for it.

/** @typedef {{ name: string, key: string, version: number | null, data: Record<string, any> }} LiveEvent */
/** @typedef {{ connection?: string, you?: string, present?: Record<string, any>[] }} Hello */
/** @typedef {{ read: () => void, event: (e: LiveEvent) => void, hello?: (data: Hello) => void }} Handlers */

/**
 * Follow a meydan live stream: one per browser, none in a hidden tab.
 * @param {string} url the stream (e.g. "/observe/stream")
 * @param {string[]} names the event names to hear
 * @param {Handlers} on
 */
export function follow(url, names, on) {
  if (!("locks" in navigator) || typeof BroadcastChannel === "undefined") return alone(url, names, on);

  const channel = new BroadcastChannel(`meydan.live:${url}`);
  /** @type {EventSource | null} */ let source = null;
  /** @type {(() => void) | null} */ let release = null;
  /** @type {AbortController | null} */ let waiting = null;
  let failed = false; // the stream answered with an error: no stream here, read once
  /** @type {Hello | null} */ let hello = null; // the leader's: what its stream's ready said
  // The leader keeps who is present now (ready's list, then presence.* events), for a tab that
  // asks later: its hello says now, not when the stream connected.
  /** @type {Map<string, Record<string, any>>} */ const present = new Map();
  const id = (/** @type {Record<string, any>} */ m) => `${m.place}|${m.key}|${m.connection}`;
  const track = (/** @type {LiveEvent} */ e) => {
    if (!e.name.startsWith("presence.")) return;
    if (e.name.endsWith(".leave")) present.delete(id(e.data));
    else present.set(id(e.data), e.data);
  };

  const deliver = (/** @type {any} */ message) => {
    if (message.kind === "read") on.read();
    else if (message.kind === "event") on.event(message.event);
    else if (message.kind === "hello") on.hello?.(message.data);
  };

  channel.onmessage = (m) => {
    if (m.data.kind === "ask") {
      if (source && hello) channel.postMessage({ kind: "hello", data: { ...hello, present: [...present.values()] } });
      return;
    }
    if (document.hidden) return; // read when seen again
    deliver(m.data);
  };

  const pass = (/** @type {any} */ message) => {
    deliver(message);
    channel.postMessage(message);
  };

  // Hold the lock: open the stream, keep it until close().
  const lead = () =>
    new Promise((done) => {
      waiting = null;
      release = /** @type {() => void} */ (done);
      let heard = false;
      const stream = new EventSource(url, { withCredentials: true });
      source = stream;
      stream.addEventListener("ready", (m) => {
        heard = true;
        hello = /** @type {Hello} */ (JSON.parse(/** @type {MessageEvent} */ (m).data || "{}"));
        present.clear();
        for (const p of hello.present ?? []) present.set(id(p), p);
        pass({ kind: "hello", data: hello });
        pass({ kind: "read" }); // listening now: everyone reads, and misses nothing after this
      });
      stream.addEventListener("reset", () => pass({ kind: "read" }));
      for (const name of names) {
        stream.addEventListener(name, (m) => {
          const event = { name, ...JSON.parse(/** @type {MessageEvent} */ (m).data) };
          track(event);
          pass({ kind: "event", event });
        });
      }
      stream.addEventListener("error", () => {
        if (stream.readyState !== EventSource.CLOSED) return; // the browser retries on its own
        failed = true; // not 200: no stream (signed out, live off); this tab reads once
        close();
        if (!heard) on.read();
      });
    });

  const open = () => {
    if (failed || source || waiting) return;
    // Lead at once if no other tab does; otherwise read now and wait to take over.
    void navigator.locks.request(url, { ifAvailable: true }, (lock) => {
      if (lock) return lead();
      on.read();
      channel.postMessage({ kind: "ask" }); // the leader's hello (presence: its connection)
      waiting = new AbortController();
      void navigator.locks.request(url, { signal: waiting.signal }, lead).catch(() => undefined);
      return undefined; // stopped waiting (the tab was hidden) is fine
    });
  };

  function close() {
    waiting?.abort();
    waiting = null;
    source?.close();
    source = null;
    hello = null;
    release?.();
    release = null;
  }

  document.addEventListener("visibilitychange", () => (document.hidden ? close() : open()));
  window.addEventListener("pagehide", close); // into the back/forward cache: let the lock go
  window.addEventListener("pageshow", (e) => e.persisted && !document.hidden && open());
  if (document.hidden) on.read(); // opened in the background: show something, follow when seen
  else open();
}

// A browser without Web Locks: a stream for this tab only.
/** @param {string} url @param {string[]} names @param {Handlers} on */
function alone(url, names, on) {
  const stream = new EventSource(url, { withCredentials: true });
  let heard = false;
  stream.addEventListener("ready", (m) => {
    heard = true;
    on.hello?.(JSON.parse(/** @type {MessageEvent} */ (m).data || "{}"));
    on.read();
  });
  stream.addEventListener("reset", on.read);
  for (const name of names) {
    stream.addEventListener(name, (m) => on.event({ name, ...JSON.parse(/** @type {MessageEvent} */ (m).data) }));
  }
  stream.addEventListener("error", () => {
    if (stream.readyState === EventSource.CLOSED && !heard) on.read();
  });
}
