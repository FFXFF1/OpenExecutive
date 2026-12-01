// Where a fresh ask goes: the person's main chat with the Executive, with its
// messages so far. If the main chat can't be read, a new chat (no id, no
// messages), as before there was a main chat.
export async function mainChatEntry<M>(
  getMain: () => Promise<{ session_id: string }>,
  getMessages: (sessionId: string) => Promise<M[]>,
): Promise<{ sessionId: string | undefined; messages: M[] }> {
  try {
    const main = await getMain();
    return { sessionId: main.session_id, messages: await getMessages(main.session_id) };
  } catch {
    return { sessionId: undefined, messages: [] };
  }
}

// Opening the main chat mounts a fresh Chat, but a turn still streaming in
// the one it replaced keeps running and still reports back. A callback made
// for an earlier entry goes to `onStale` (or nowhere), never to `fn`, so it
// can't point the chat on screen at the session it finished in.
export function fromEntry<A extends unknown[]>(
  entry: number,
  current: () => number,
  fn: (...args: A) => void,
  onStale?: (...args: A) => void,
): (...args: A) => void {
  return (...args: A) => {
    if (entry === current()) fn(...args);
    else onStale?.(...args);
  };
}
