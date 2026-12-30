import { ArrowLeft, History } from "lucide-react";
import { useState } from "react";
import { api, messageOf } from "./api";
import { CodeDiff, type Language } from "./code-editor";
import { type Item, useData } from "./data";
import { Dialog, ErrorText } from "./ui";

type Version = { version: number; person: string | null; saved_at: string; size: number };

const LANGUAGE: Record<Item["kind"], Language> = { query: "sql", notebook: "python", dashboard: "sql", app: "python" };

const moment = (time: string) => new Date(time).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

type Parts = {
  cells?: { type: string; name?: string; source: string }[];
  widgets?: { title: string; type: string; sql: string }[];
  filters?: { label: string; type: string; sql?: string }[];
  files?: { name: string; text: string }[];
};

/** The content as a person reads it, so that two of them can be compared. */
function readable(kind: Item["kind"], content: string): string {
  if (kind === "query") return content;
  try {
    const { cells = [], widgets = [], filters = [], files = [] } = JSON.parse(content) as Parts;
    const mark = kind === "dashboard" ? "--" : "#";
    return [
      ...cells.map((cell) => [cell.type.toUpperCase() + (cell.name ? `, result as ${cell.name}` : ""), cell.source]),
      ...filters.map((filter) => [`Filter ${filter.label} (${filter.type})`, filter.sql ?? ""]),
      ...widgets.map((widget) => [`${widget.title} (${widget.type})`, widget.sql]),
      ...files.map((file) => [file.name, file.text]),
    ]
      .map(([title, text]) => `${mark} ${title}\n${text}`)
      .join("\n\n");
  } catch {
    return content;
  }
}

/** The earlier versions of a query, notebook, dashboard or app, and the way back to one of them. */
export function VersionsButton({
  item,
  content,
  canChange,
  before,
  onRestored,
}: {
  item: Item;
  /** As it is on the page now. */
  content: string;
  canChange: boolean;
  /** Saves what is not saved yet, so that it stays in the list too. */
  before?: () => Promise<void>;
  onRestored: () => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        className="icon"
        title="Earlier versions"
        aria-label="Earlier versions"
        onClick={async () => {
          await before?.();
          setOpen(true);
        }}
      >
        <History size={18} />
      </button>
      {open && (
        <Dialog title={`Earlier versions of ${item.name}`} onClose={() => setOpen(false)}>
          <Versions
            item={item}
            content={content}
            canChange={canChange}
            onRestored={() => {
              setOpen(false);
              onRestored();
            }}
          />
          <div className="actions">
            <button type="button" onClick={() => setOpen(false)}>
              Close
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}

function Versions({
  item,
  content,
  canChange,
  onRestored,
}: {
  item: Item;
  content: string;
  canChange: boolean;
  onRestored: () => void;
}) {
  const path = `/items/${item.id}/versions`;
  const { data, error } = useData<Version[]>(path);
  const [seen, setSeen] = useState<Version>();
  if (!data) return error ? <ErrorText>{error}</ErrorText> : <p className="muted">Loading…</p>;
  if (seen)
    return (
      <OldText
        path={`${path}/${seen.version}`}
        version={seen}
        now={readable(item.kind, content)}
        kind={item.kind}
        onBack={() => setSeen(undefined)}
        onRestored={canChange ? onRestored : undefined}
      />
    );
  return (
    <div className="versions">
      <p className="muted">
        LakeDojo keeps the last 100 versions. Changes that one person makes within ten minutes count as one.
      </p>
      {data.length === 0 ? (
        <p>There is no earlier version yet. One appears here after the next change.</p>
      ) : (
        <ul className="card list">
          {data.map((version) => (
            <li key={version.version}>
              <span className="grow">
                <button className="link" onClick={() => setSeen(version)}>
                  {moment(version.saved_at)}
                </button>
                <small className="muted">{version.person ?? "Someone who left"}</small>
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function OldText({
  path,
  version,
  now,
  kind,
  onBack,
  onRestored,
}: {
  path: string;
  version: Version;
  now: string;
  kind: Item["kind"];
  onBack: () => void;
  onRestored?: () => void;
}) {
  const { data, error } = useData<{ content: string }>(path);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const old = data && readable(kind, data.content);

  async function restore() {
    setBusy(true);
    try {
      await api(`${path}/restore`, "POST");
      onRestored!();
    } catch (e) {
      setProblem(messageOf(e));
      setBusy(false);
    }
  }

  return (
    <div className="versions">
      <div className="title-row">
        <button className="link" onClick={onBack}>
          <ArrowLeft size={16} /> All versions
        </button>
        {onRestored && old !== now && (
          <button className="primary" disabled={busy || !data} onClick={restore}>
            Restore this version
          </button>
        )}
      </div>
      <p className="muted">
        {moment(version.saved_at)}, {version.person ?? "someone who left"}.{" "}
        {old === now
          ? "The text is the same as now."
          : "Green lines come back when you restore it, and red lines go. How it is now stays in this list."}
      </p>
      <ErrorText>{problem || error}</ErrorText>
      {old !== undefined && (
        <div className="old-text">
          <CodeDiff before={now} after={old} language={LANGUAGE[kind]} />
        </div>
      )}
    </div>
  );
}
