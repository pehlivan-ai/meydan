/** @param {Options} options */
export function conversation(options?: Options): {
    state: State;
    connect: () => {
        state: State;
        labels: {
            conversations: string;
            message: string;
            send: string;
            agentWriting: string;
            writing: (names: string) => string;
            alsoWriting: (names: string) => string;
            answered: (who: string) => string;
            sendAnyway: string;
            dismiss: string;
            agent: string;
            someone: string;
            closed: string;
            notSent: string;
        };
        root: () => Record<string, any>;
        list: () => Record<string, any>;
        item: (row: any) => Record<string, any>;
        back: () => Record<string, any>;
        here: (key?: string | null) => {
            who: string;
            name: string | null;
            writing: boolean;
        }[];
        desk: () => Record<string, any>;
        switch: () => Record<string, any>;
        thread: () => Record<string, any>;
        lines: () => any;
        thinking: () => Record<string, any>;
        typing: () => Record<string, any>;
        writers: () => {
            who: string;
            name: string | null;
            writing: boolean;
        }[];
        composer: () => Record<string, any>;
        field: () => Record<string, any>;
        send: () => Record<string, any>;
        warn: () => Record<string, any>;
        stopped: () => Record<string, any>;
        sendAnyway: () => Record<string, any>;
        dismiss: () => Record<string, any>;
        note: () => Record<string, any>;
    };
    subscribe(listener: (change: Change) => void): () => boolean;
    start(): void;
    select: (id: string | null) => void;
    type: (text: string) => void;
    send: (anyway?: boolean) => Promise<void>;
    refresh: () => Promise<void>;
    takeOver: () => Promise<void>;
    handBack: () => Promise<void>;
};
/**
 * Put a part's props on an element: attributes (null/false removes), `on*` handlers (replaced,
 * never stacked), `value`, `hidden`, `disabled`, `textContent`. Safe to call on every render.
 * @param {HTMLElement} element @param {Record<string, any>} props
 */
export function spread(element: HTMLElement, props: Record<string, any>): void;
export namespace ENGLISH {
    let conversations: string;
    let message: string;
    let send: string;
    let agentWriting: string;
    function writing(names: string): string;
    function alsoWriting(names: string): string;
    function answered(who: string): string;
    let sendAnyway: string;
    let dismiss: string;
    let agent: string;
    let someone: string;
    let closed: string;
    let notSent: string;
}
/**
 * what changed, for a partial redraw
 */
export type Change = "list" | "thread" | "tick" | "presence" | "composer";
/**
 * every text the part says
 */
export type Labels = typeof ENGLISH;
export type Options = {
    /**
     * where the app mounted meydan's routes
     */
    routes?: {
        observe?: string;
        operator?: string;
    } | undefined;
    /**
     * the app's texts; English when not given
     */
    labels?: Partial<{
        conversations: string;
        message: string;
        send: string;
        agentWriting: string;
        writing: (names: string) => string;
        alsoWriting: (names: string) => string;
        answered: (who: string) => string;
        sendAnyway: string;
        dismiss: string;
        agent: string;
        someone: string;
        closed: string;
        notSent: string;
    }> | undefined;
    /**
     * the open conversation is the app's (e.g. the URL)
     */
    selected?: (() => string | null) | undefined;
    /**
     * told when another one is chosen
     */
    onSelect?: ((id: string | null) => void) | undefined;
    /**
     * false: no live stream, read once
     */
    stream?: boolean | undefined;
    fetch?: typeof fetch | undefined;
};
export type State = {
    rows: any[];
    open: string | null;
    detail: any | null;
    desk: any | null;
    thinking: boolean;
    draft: string;
    draftSeen: string | null;
    lastSeen: string | null;
    stopped: {
        who: string;
    } | null;
    note: "closed" | "notSent" | null;
    sending: boolean;
    signedOut: boolean;
    failed: boolean;
};
/**
 * someone on the team here
 */
export type Here = {
    who: string;
    name: string | null;
    writing: boolean;
};
