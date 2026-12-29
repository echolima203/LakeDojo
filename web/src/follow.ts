import { ApiError, inWorkspace } from "./api";

/** Waits a moment, but not longer than until the person is back or the network is. */
export const soon = (ms: number) =>
  new Promise<void>((resolve) => {
    const stop = new AbortController();
    const go = () => {
      stop.abort();
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(go, ms);
    window.addEventListener("online", go, stop);
    document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && go(), stop);
  });

/** Follows work in the background: one line of JSON per event, until it ends. */
export async function follow<Event>(path: string, onEvents: (events: Event[]) => void): Promise<void> {
  const reply = await fetch(`/api${path}`, { headers: inWorkspace() });
  if (!reply.ok || !reply.body) throw new ApiError(reply.status, "The connection was lost. Open this page again.");
  const reader = reply.body.pipeThrough(new TextDecoderStream()).getReader();
  let rest = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    const lines = (rest + value).split("\n");
    rest = lines.pop() ?? "";
    if (lines.length) onEvents(lines.map((line) => JSON.parse(line) as Event));
  }
}
