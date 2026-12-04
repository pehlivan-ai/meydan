/** @typedef {{ name: string, key: string, version: number | null, data: Record<string, any> }} LiveEvent */
/** @typedef {{ connection?: string, you?: string, present?: Record<string, any>[] }} Hello */
/** @typedef {{ read: () => void, event: (e: LiveEvent) => void, hello?: (data: Hello) => void }} Handlers */
/**
 * Follow a meydan live stream: one per browser, none in a hidden tab.
 * @param {string} url the stream (e.g. "/observe/stream")
 * @param {string[]} names the event names to hear
 * @param {Handlers} on
 */
export function follow(url: string, names: string[], on: Handlers): void;
export type LiveEvent = {
    name: string;
    key: string;
    version: number | null;
    data: Record<string, any>;
};
export type Hello = {
    connection?: string;
    you?: string;
    present?: Record<string, any>[];
};
export type Handlers = {
    read: () => void;
    event: (e: LiveEvent) => void;
    hello?: (data: Hello) => void;
};
