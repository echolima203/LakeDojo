import { useEffect, useRef, useState } from "react";
import { api, ApiError, messageOf } from "./api";
import type { SavedItem } from "./data";

const SAVE_AFTER = 1000;

/** Saves an item a moment after the last change, one at a time, and at once when the person leaves the page. */
export function useAutosave(opened: SavedItem, content: string, canChange: boolean, setError: (text: string) => void) {
  const [saveState, setSaveState] = useState<"saved" | "waiting" | "failed">("saved");
  const version = useRef(opened.version);
  const savedContent = useRef(opened.content);
  const saving = useRef<Promise<void>>(undefined);
  const conflict = useRef(false); // someone else saved, so saving again would never work
  const latestContent = useRef(content);
  latestContent.current = content;

  async function saveAll() {
    // So that this never ends before save() has noted that it runs.
    await Promise.resolve();
    try {
      while (latestContent.current !== savedContent.current) {
        const sent = latestContent.current;
        const saved = await api<SavedItem>(`/items/${opened.id}`, "PATCH", { version: version.current, content: sent });
        version.current = saved.version;
        savedContent.current = sent;
      }
      setSaveState("saved");
      setError("");
    } catch (e) {
      conflict.current = e instanceof ApiError && e.status === 409;
      setSaveState("failed");
      setError(messageOf(e));
    } finally {
      saving.current = undefined;
    }
  }

  /** Ends when everything is saved, or when that failed. */
  async function save() {
    if (conflict.current) return;
    saving.current ??= saveAll();
    await saving.current;
  }

  const start = useRef(content);
  useEffect(() => {
    // Opening something is not a change, even if it was written in another way.
    if (!canChange || conflict.current || content === start.current) return;
    start.current = "";
    if (content === savedContent.current && !saving.current) {
      setSaveState("saved");
      return;
    }
    setSaveState("waiting");
    const timer = setTimeout(save, SAVE_AFTER);
    return () => clearTimeout(timer);
  }, [content]);

  useEffect(() => {
    if (saveState === "saved") return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [saveState]);

  const atEnd = useRef(() => {});
  atEnd.current = () => {
    if (saveState !== "saved") save();
  };
  useEffect(() => () => atEnd.current(), []);

  return { saveState, save, version, isSaved: () => latestContent.current === savedContent.current };
}

export const SAVE_TEXT = { saved: "Saved", waiting: "Saving…", failed: "Not saved" };
