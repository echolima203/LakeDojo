import { createContext, useContext, useEffect, useState } from "react";
import { api, type User } from "./api";

/** An answer that is on its way, or that nobody has looked at yet. */
export type Waiting = {
  question: number;
  chat: number;
  /** Where it was asked. */
  path: string;
  place: string;
  ready: boolean;
};

/** Shifu beside the page. There is one button for it, at the top, and one panel. An editor puts its own
 * contents in the panel, because Shifu can change what is in it. */
export type Beside = {
  open: boolean;
  /** When it was opened. Then it slides in, but not again on each new page. */
  openedAt: number;
  show: (open: boolean) => void;
  /** The chat goes on from page to page. A notebook has one of its own. */
  chat?: number;
  setChat: (chat?: number) => void;
  waiting?: Waiting;
  setWaiting: (waiting?: Waiting) => void;
  /** Where the browser keeps a message that is not sent yet. */
  draftKey: (place: string) => string;
};

export const BesideContext = createContext<Beside | null>(null);
export const useBeside = () => useContext(BesideContext)!;

/** From this width Shifu has a place beside the page. Below it, Shifu covers it. */
export const WIDE = "(min-width: 1000px)";
const OPEN = "shifu-open";
const LOOK_AGAIN = 2_000;

/** On a wide screen it is open again after a reload. The chat lasts as long as the browser tab. */
export function useBesideState(user: User): Beside {
  const key = `shifu-chat-${user.id}`;
  const [open, setOpen] = useState(() => !!localStorage.getItem(OPEN) && matchMedia(WIDE).matches);
  const [openedAt, setOpenedAt] = useState(0);
  const [chat, setChat] = useState(() => Number(sessionStorage.getItem(key)) || undefined);
  const [waiting, setWaiting] = useWaiting(user);
  return {
    open,
    openedAt,
    show: (show) => {
      if (show) localStorage.setItem(OPEN, "yes");
      else localStorage.removeItem(OPEN);
      if (show && !open) setOpenedAt(Date.now());
      setOpen(show);
    },
    chat,
    setChat: (id) => {
      if (id) sessionStorage.setItem(key, String(id));
      else sessionStorage.removeItem(key);
      setChat(id);
    },
    waiting,
    setWaiting,
    draftKey: (place) => `shifu-draft-${user.id}-${place}`,
  };
}

/** Shifu goes on when the person leaves the page, so every page, in every browser tab, can say so. */
function useWaiting(user: User) {
  const key = `shifu-waiting-${user.id}`;
  const read = () => JSON.parse(localStorage.getItem(key) ?? "null") as Waiting | undefined;
  const [waiting, setWaiting] = useState(() => read() ?? undefined);

  function keep(next?: Waiting) {
    if (next) localStorage.setItem(key, JSON.stringify(next));
    else localStorage.removeItem(key);
    setWaiting(next);
  }

  useEffect(() => {
    const changed = (event: StorageEvent) => event.key === key && setWaiting(read() ?? undefined);
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, [key]);

  useEffect(() => {
    if (!waiting || waiting.ready) return;
    const timer = setInterval(async () => {
      const now = await api<{ running: boolean }>(`/shifu/questions/${waiting.question}`).catch(() => undefined);
      // Another page can have shown the answer in the meantime, or there is a newer question.
      if (now && !now.running && read()?.question === waiting.question) keep({ ...waiting, ready: true });
    }, LOOK_AGAIN);
    return () => clearInterval(timer);
  }, [waiting?.question, waiting?.ready]);

  return [waiting, keep] as const;
}
