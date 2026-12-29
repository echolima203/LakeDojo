import { useCallback, useEffect, useState } from "react";
import { api, ApiError, messageOf } from "./api";

/** Loads something from the server, and again when reload() is called. */
export const TABLES_CHANGED = "lakedojo-tables-changed";

export function useData<T>(path: string) {
  const [state, setState] = useState<{ path: string; data?: T; error?: string; missing?: boolean }>({ path });
  const [turn, setTurn] = useState(0);
  useEffect(() => {
    let current = true;
    api<T>(path).then(
      (data) => current && setState({ path, data }),
      (e) => current && setState({ path, error: messageOf(e), missing: e instanceof ApiError && e.status === 404 }),
    );
    return () => {
      current = false;
    };
  }, [path, turn]);
  // Shifu's panel stands beside the pages, so a table can change while a page shows it.
  useEffect(() => {
    if (!path.startsWith("/schemas")) return;
    const again = () => setTurn((n) => n + 1);
    window.addEventListener(TABLES_CHANGED, again);
    return () => window.removeEventListener(TABLES_CHANGED, again);
  }, [path]);
  const reload = useCallback(() => setTurn((n) => n + 1), []);
  // Never show the previous page's data under a new address.
  return { ...(state.path === path ? state : { path }), reload };
}

export type Level = "read" | "write";

export type Schema = {
  name: string;
  description: string;
  everyone: Level | null;
  owner: string;
  access: Level | "manage";
};

export type StoredFile = { id: string; name: string; size: number; uploaded_by: string; uploaded_at: string };

export type SchemaDetails = Schema & { tables: { name: string; description: string; view?: boolean }[]; files: StoredFile[] };

/** A plain number is a year or an id, also when its name doesn't show that. */
export type Column = { name: string; type: string; plain?: boolean };

export type Table = {
  name: string;
  description: string;
  access: Schema["access"];
  columns: Column[];
  /** Nobody counts the rows of a view, and they are asked for separately. */
  row_count: number | null;
  rows: (string | null)[][];
  /** Without the SQL for someone who may not read everything behind the view. */
  view?: { sql: string | null; names: string[]; maker: string; changed_at: string };
};

export const NAME_RULES = {
  pattern: "[a-z][a-z0-9_]{0,62}",
  title: "Lowercase letters, digits and _, starting with a letter",
};
export const NAME_HINT = "Lowercase letters, digits and _. No spaces.";

/** Turns a file name into a valid table name. */
export function suggestName(fileName: string): string {
  const name = fileName
    .replace(/\.[^.]*$/, "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  return (/^[a-z]/.test(name) ? name : `t_${name}`).slice(0, 63).replace(/_+$/, "");
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

/** A saved query, notebook, dashboard or app, as it looks to the person who is signed in. */
export type Item = {
  id: number;
  kind: "query" | "notebook" | "dashboard" | "app";
  name: string;
  version: number;
  owner: string;
  updated_by: string;
  updated_at: string;
  /** Set only for the owner: folders are personal. */
  folder_id: number | null;
  favorite: boolean;
  opened_at: string | null;
  shared: boolean;
  access: Schema["access"];
};

export type SavedItem = Item & { content: string };

const PAGES = { query: "sql", notebook: "notebooks", dashboard: "dashboards", app: "apps" };
export const itemLink = (item: Pick<Item, "id" | "kind">) => `/${PAGES[item.kind]}/${item.id}`;

export type Folder = { id: number; parent_id: number | null; name: string };

/** Folders with their full path, such as "Reports / 2026", in alphabetical order. */
export function folderPaths(folders: Folder[]): { id: number; path: string }[] {
  const pathOf = (folder: Folder): string => {
    const parent = folders.find((f) => f.id === folder.parent_id);
    return parent ? `${pathOf(parent)} / ${folder.name}` : folder.name;
  };
  return folders.map((f) => ({ id: f.id, path: pathOf(f) })).sort((a, b) => a.path.localeCompare(b.path));
}
