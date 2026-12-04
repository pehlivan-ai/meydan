/** @typedef {{ place: string, key: string, who: string, name: string | null, connection: string, state: Record<string, any>, since: string }} Member */
/** @typedef {{ who: string, name: string | null, states: Record<string, any>[] }} Person */
/**
 * @param {{
 *   place: string,
 *   say: (key: string, state: Record<string, any> | null, connection: string) => unknown,
 *   changed?: () => void,
 * }} options
 */
export function presence({ place, say, changed }: {
    place: string;
    say: (key: string, state: Record<string, any> | null, connection: string) => unknown;
    changed?: () => void;
}): {
    hello: (data: Record<string, any>) => void;
    event: (e: {
        name: string;
        data: any;
    }) => boolean;
    at: (key: string | null, state?: Record<string, any>) => void;
    others: (key: string) => Person[];
    keys: () => string[];
    you: () => string | null;
};
export type Member = {
    place: string;
    key: string;
    who: string;
    name: string | null;
    connection: string;
    state: Record<string, any>;
    since: string;
};
export type Person = {
    who: string;
    name: string | null;
    states: Record<string, any>[];
};
