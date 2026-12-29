import {
  AppWindow,
  BellRing,
  BookOpen,
  Cable,
  CalendarClock,
  ChartColumn,
  Database,
  Eye,
  File,
  FileCode2,
  FolderClosed,
  Search,
  Sigma,
  Table2,
} from "lucide-react";
import { type KeyboardEvent, useEffect, useId, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { areas } from "./areas";
import { api } from "./api";
import { MOST_TABLES, tableLink } from "./connected";
import { useData } from "./data";
import { Dialog, ErrorText } from "./ui";

const KINDS = {
  table: { name: "Table", icon: Table2, link: (n: Name) => `/catalog/${n.of}/tables/${n.name}` },
  view: { name: "View", icon: Eye, link: (n: Name) => `/catalog/${n.of}/tables/${n.name}` },
  query: { name: "Query", icon: FileCode2, link: (n: Name) => `/sql/${n.id}` },
  notebook: { name: "Notebook", icon: BookOpen, link: (n: Name) => `/notebooks/${n.id}` },
  dashboard: { name: "Dashboard", icon: ChartColumn, link: (n: Name) => `/dashboards/${n.id}` },
  app: { name: "App", icon: AppWindow, link: (n: Name) => `/apps/${n.id}` },
  job: { name: "Job", icon: CalendarClock, link: (n: Name) => `/jobs/${n.id}` },
  alert: { name: "Alert", icon: BellRing, link: (n: Name) => `/alerts/${n.id}` },
  connected: {
    name: "Table",
    icon: Table2,
    link: (n: Name) => tableLink(n.of ?? "", { schema: n.schema ?? "", name: n.name }),
  },
  metric: { name: "Metric", icon: Sigma, link: () => "/metrics" },
  schema: { name: "Schema", icon: Database, link: (n: Name) => `/catalog/${n.name}` },
  folder: { name: "Folder", icon: FolderClosed, link: (n: Name) => `/workspace?folder=${n.id}` },
  file: { name: "File", icon: File, link: (n: Name) => `/catalog/${n.of}` },
  connection: { name: "Connection", icon: Cable, link: (n: Name) => `/connections/${n.name}` },
};
type Name = {
  kind: keyof typeof KINDS;
  name: string;
  id?: number;
  /** The schema of a table or file, or the owner of a query, notebook or dashboard. */
  of?: string;
  /** Of a table in a connected database, whose connection is in "of". */
  schema?: string;
};

const SHOWN = 30;

const plain = (text: string) =>
  text
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();

/** Every word must be in the name. A name that starts with the text comes first. */
function search(names: Name[], text: string): Name[] {
  const wanted = plain(text).trim();
  if (!wanted) return [];
  const words = wanted.split(/\s+/);
  const rank = (name: string) => {
    if (name === wanted) return 0;
    if (name.startsWith(wanted)) return 1;
    return name.split(/[^\p{L}\p{N}]+/u).some((part) => part.startsWith(words[0])) ? 2 : 3;
  };
  return names
    .map((item) => {
      const name = plain(item.name);
      const inside = item.kind === "table" || item.kind === "view" || item.kind === "file" || item.kind === "connected";
      const all = inside ? plain([item.of, item.schema, item.name].filter(Boolean).join(".")) : name;
      return { item, all, rank: Math.min(rank(name), rank(all)) };
    })
    .filter(({ all }) => words.every((word) => all.includes(word)))
    .sort((a, b) => a.rank - b.rank || a.all.length - b.all.length || a.all.localeCompare(b.all))
    .map(({ item }) => item);
}

/** A database with very many tables is not complete in the names, so the server searches there. */
function useMoreTables(names: Name[] | undefined, text: string): Name[] {
  const [more, setMore] = useState<Name[]>([]);
  const cut = useMemo(() => {
    const counts = new Map<string, number>();
    for (const n of names ?? []) if (n.kind === "connected") counts.set(n.of!, (counts.get(n.of!) ?? 0) + 1);
    return [...counts.values()].some((count) => count >= MOST_TABLES);
  }, [names]);
  const words = text.trim();
  useEffect(() => {
    if (!cut || !words) return;
    let current = true;
    const timer = setTimeout(() => {
      api<Name[]>(`/names/connected?${new URLSearchParams({ words })}`).then(
        (found) => current && setMore(found),
        () => undefined,
      );
    }, 250);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [cut, words]);
  return more;
}

export function SearchButton() {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    function press(event: globalThis.KeyboardEvent) {
      if (event.key.toLowerCase() !== "k" || !(event.ctrlKey || event.metaKey) || event.shiftKey || event.altKey) return;
      // Another dialog may hold something that isn't saved.
      if (document.querySelector("dialog[open]")) return;
      event.preventDefault();
      setOpen(true);
    }
    // First, because the code editor uses the same keys.
    window.addEventListener("keydown", press, true);
    return () => window.removeEventListener("keydown", press, true);
  }, []);
  const mac = /Mac|iPhone|iPad/.test(navigator.userAgent);
  return (
    <>
      <button className="search-button" aria-label="Search" onClick={() => setOpen(true)}>
        <Search size={16} /> <span>Search</span> <kbd>{mac ? "⌘ K" : "Ctrl K"}</kbd>
      </button>
      {open && <SearchDialog onClose={() => setOpen(false)} />}
    </>
  );
}

function SearchDialog({ onClose }: { onClose: () => void }) {
  const { data: names, error } = useData<Name[]>("/names");
  const [text, setText] = useState("");
  const [active, setActive] = useState(0);
  const list = useRef<HTMLUListElement>(null);
  const id = useId();
  const navigate = useNavigate();
  const pages = text.trim() ? areas.filter((area) => plain(area.name).startsWith(plain(text.trim()))) : [];
  const more = useMoreTables(names, text);
  const all = useMemo(() => {
    const known = new Set(names?.filter((n) => n.kind === "connected").map((n) => tableLink(n.of!, { schema: n.schema!, name: n.name })));
    return [...(names ?? []), ...more.filter((n) => !known.has(tableLink(n.of!, { schema: n.schema!, name: n.name })))];
  }, [names, more]);
  const matches = search(all, text);
  const results = [
    ...pages.map((area) => ({ key: area.path, name: area.name, about: "Page", icon: area.icon, link: area.path })),
    ...matches.slice(0, SHOWN).map((n) => ({
      key: `${n.kind}:${n.of}:${n.schema}:${n.id ?? n.name}`,
      name: n.name,
      about: n.kind === "table" || n.kind === "view" || n.kind === "file" || n.kind === "connected"
          ? `${KINDS[n.kind].name} in ${[n.of, n.schema].filter(Boolean).join(".")}`
          : KINDS[n.kind].name,
      icon: KINDS[n.kind].icon,
      link: KINDS[n.kind].link(n),
    })),
  ];
  const at = Math.min(active, results.length - 1);
  useEffect(() => {
    list.current?.children[at]?.scrollIntoView({ block: "nearest" });
  }, [at]);

  function go(link: string) {
    onClose();
    navigate(link);
  }
  function press(event: KeyboardEvent) {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (step && results.length) {
      event.preventDefault();
      setActive((at + step + results.length) % results.length);
    } else if (event.key === "Enter" && results[at]) {
      event.preventDefault();
      go(results[at].link);
    }
  }
  return (
    <Dialog title="Search" onClose={onClose}>
      <div className="search">
        <input
          className="filter"
          type="text"
          role="combobox"
          aria-label="Name"
          aria-expanded={results.length > 0}
          aria-controls={id}
          aria-activedescendant={results[at] && `${id}-${at}`}
          placeholder="Name of a table, notebook, query, dashboard…"
          autoFocus
          autoComplete="off"
          spellCheck={false}
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            setActive(0);
          }}
          onKeyDown={press}
        />
        <ErrorText>{error}</ErrorText>
        <ul ref={list} id={id} role="listbox" aria-label="Results">
          {results.map(({ key, name, about, icon: Icon, link }, i) => (
            <li
              key={key}
              id={`${id}-${i}`}
              role="option"
              aria-selected={i === at}
              onPointerMove={() => setActive(i)}
              onClick={() => go(link)}
            >
              <Icon size={18} />
              <span className="grow">{name}</span>
              <small className="muted">{about}</small>
            </li>
          ))}
        </ul>
        <p className="muted" role="status">
          {!text.trim()
            ? "Finds names only, not what is inside."
            : !names && !error
              ? "Loading…"
              : results.length === 0
                ? "Nothing has this name."
                : matches.length > SHOWN && `First ${SHOWN} of ${matches.length.toLocaleString()}`}
        </p>
        <div className="actions">
          <button onClick={onClose}>Close</button>
        </div>
      </div>
    </Dialog>
  );
}
