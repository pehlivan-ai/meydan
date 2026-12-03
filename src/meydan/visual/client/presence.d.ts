export type Member = {
  place: string;
  key: string;
  who: string;
  name: string | null;
  connection: string;
  state: Record<string, any>;
  since: string;
};
export type Person = { who: string; name: string | null; states: Record<string, any>[] };
export type Presence = {
  /** The stream's `ready` data (pass `follow`'s `hello`). */
  hello(data: Record<string, any>): void;
  /** A live event: true when it was this place's presence (and is applied). */
  event(e: { name: string; data: any }): boolean;
  /** This tab is at `key` with `state` (null: nowhere). Said only when it changes. */
  at(key: string | null, state?: Record<string, any>): void;
  /** Who else is at `key`: one entry per person, you left out. */
  others(key: string): Person[];
  keys(): string[];
  you(): string | null;
};
export function presence(options: {
  place: string;
  say: (key: string, state: Record<string, any> | null, connection: string) => unknown;
  changed?: () => void;
}): Presence;
