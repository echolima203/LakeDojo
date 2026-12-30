import { Check, TriangleAlert, Undo2 } from "lucide-react";
import { useState } from "react";
import { api, ApiError, messageOf } from "./api";
import { DataTable } from "./catalog";
import { type Column, TABLES_CHANGED } from "./data";
import { Dialog, ErrorText, Form } from "./ui";

/**
 * A change to a table that Shifu proposed. LakeDojo read the statement and the table itself to
 * fill this in. Only the title is Shifu's.
 */
export type ProposedChange = {
  type: "change";
  id: string;
  title: string;
  kind: "create" | "replace" | "insert" | "update" | "delete" | "drop" | "create_view" | "replace_view" | "drop_view";
  table: string;
  sql: string;
  /** Of the table when the numbers were read. */
  version: string;
  /** How many rows the table has. */
  total: number | null;
  /** How many rows are new, change or go. Unknown when LakeDojo can't tell. */
  affected: number | null;
  columns: Column[];
  rows: (string | null)[][];
  can_undo: boolean;
  state: "open" | "done" | "undone";
};

const rows = (count: number) => `${count.toLocaleString("en")} ${count === 1 ? "row" : "rows"}`;

const BUTTON = {
  create: "Create table",
  replace: "Replace table",
  insert: "Add rows",
  update: "Change rows",
  delete: "Delete rows",
  drop: "Delete table",
  create_view: "Create view",
  replace_view: "Replace view",
  drop_view: "Delete view",
};

const HEADING = {
  create: "Create the table",
  replace: "Replace the table",
  insert: "Add rows to",
  update: "Change rows in",
  delete: "Delete rows from",
  drop: "Delete the table",
  create_view: "Create the view",
  replace_view: "Replace the view",
  drop_view: "Delete the view",
};

/** What it does, with the numbers that LakeDojo counted. */
function effect({ kind, table, total, affected }: ProposedChange) {
  const some = affected === null ? "an unknown number of rows" : rows(affected);
  const share =
    affected === null || total === null
      ? some
      : affected === total && total > 0
        ? `all ${rows(total)}`
        : `${affected.toLocaleString("en")} of ${rows(total)}`;
  switch (kind) {
    case "create":
      return `This makes a new table with ${some}.`;
    case "insert":
      return `This adds ${some} to the ${rows(total ?? 0)} of ${table}.`;
    case "replace":
      return `This replaces everything in ${table}: its ${rows(total ?? 0)} go, and ${some} come instead.`;
    case "update":
      return `This changes ${share} in ${table}.`;
    case "delete":
      return `This deletes ${share} from ${table}.`;
    case "drop":
      return `This deletes ${table} with all its data: ${rows(total ?? 0)}.`;
    case "create_view":
      return "This makes a view: a query with a name, which runs each time someone reads it. It changes no table.";
    case "replace_view":
      return `This replaces the SQL of ${table}, also for whoever uses it. No table changes.`;
    case "drop_view":
      return `This deletes the view ${table}. What reads it stops working. No table changes.`;
  }
}

function done({ kind, table, affected }: ProposedChange) {
  const some = affected === null ? "The rows" : rows(affected);
  switch (kind) {
    case "create":
      return `${table} was created.`;
    case "insert":
      return `${some} added to ${table}.`;
    case "replace":
      return `${table} was replaced.`;
    case "update":
      return `${some} changed in ${table}.`;
    case "delete":
      return `${some} deleted from ${table}.`;
    case "drop":
    case "drop_view":
      return `${table} was deleted.`;
    case "create_view":
      return `${table} was created.`;
    case "replace_view":
      return `${table} was replaced.`;
  }
}

const undone = ({ kind, table }: ProposedChange) =>
  kind.startsWith("drop") ? `Undone. ${table} is back.` : kind.startsWith("create") ? `Undone. ${table} is gone again.` : `Undone. ${table} has the rows it had before.`;

const PREVIEW = {
  create: "The new rows",
  replace: "The new rows",
  insert: "The new rows",
  update: "These rows change, as they are now",
  delete: "These rows go",
  drop: "",
  create_view: "Its rows now",
  replace_view: "Its rows now",
  drop_view: "",
};

export function TableChangeCard({
  proposal,
  question,
  ready,
}: {
  proposal: ProposedChange;
  question: number;
  /** The answer it belongs to is complete. */
  ready: boolean;
}) {
  const [change, setChange] = useState(proposal);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [renewed, setRenewed] = useState(false);

  const place = `/shifu/questions/${question}/changes/${change.id}`;
  const loses = !["create", "insert", "create_view"].includes(change.kind);
  const undoable = change.can_undo
    ? change.kind.startsWith("drop")
      ? "You can undo it here or in the trash."
      : "You can undo it here, as long as nobody changes the table again."
    : "This can't be undone.";

  async function send(what: "accept" | "undo") {
    setBusy(true);
    setError("");
    try {
      setChange(
        await api<ProposedChange>(`${place}/${what}`, "POST", what === "accept" ? { version: change.version } : undefined),
      );
      window.dispatchEvent(new Event(TABLES_CHANGED));
    } catch (e) {
      // The table is not what the person was looking at, so show what it would do now.
      if (e instanceof ApiError && e.status === 412) {
        try {
          setChange(await api<ProposedChange>(`${place}/look`, "POST"));
          setRenewed(true);
        } catch (again) {
          setError(messageOf(again));
        }
      } else setError(messageOf(e));
    } finally {
      setBusy(false);
      setAsking(false);
    }
  }

  return (
    <section className="card query table-change" aria-label={`${HEADING[change.kind]} ${change.table}`}>
      <h3>
        {HEADING[change.kind]} {change.table}
      </h3>
      {change.title && <p className="muted">Shifu: {change.title}</p>}
      {change.state === "open" && (
        <>
          {loses ? (
            <div className="warning" role="note">
              <TriangleAlert size={18} />
              <p>
                <strong>{effect(change)}</strong> {undoable}
              </p>
            </div>
          ) : (
            <p>
              {effect(change)} {undoable}
            </p>
          )}
          {change.rows.length > 0 && (
            <details open={!loses || undefined}>
              <summary className="muted">
                {PREVIEW[change.kind]}
                {change.affected !== null && change.affected > change.rows.length && `, the first ${change.rows.length}`}
              </summary>
              <DataTable columns={change.columns} rows={change.rows} />
            </details>
          )}
        </>
      )}
      <details>
        <summary className="muted">SQL</summary>
        <div className="code-block">
          <pre>{change.sql}</pre>
        </div>
      </details>
      {renewed && change.state === "open" && (
        <p role="status">The table has changed in the meantime. These are the new numbers, and nothing was run.</p>
      )}
      <ErrorText>{error}</ErrorText>
      {change.state === "open" ? (
        <div className="buttons">
          <button
            className={loses ? "danger" : "primary"}
            disabled={busy || !ready}
            onClick={() => (loses ? setAsking(true) : send("accept"))}
          >
            {busy ? "Running…" : BUTTON[change.kind] + (loses ? "…" : "")}
          </button>
          <small className="muted">Nothing happens until you click.</small>
        </div>
      ) : (
        <div className="done" role="status">
          {change.state === "done" ? <Check size={16} /> : <Undo2 size={16} />}
          <span>{change.state === "done" ? done(change) : undone(change)}</span>
          {change.state === "done" && change.can_undo && (
            <button disabled={busy} onClick={() => send("undo")}>
              {busy ? "Undoing…" : "Undo"}
            </button>
          )}
        </div>
      )}
      {asking && (
        <Dialog title={`${HEADING[change.kind]} ${change.table}?`} onClose={() => setAsking(false)}>
          <Form submit={BUTTON[change.kind]} danger onCancel={() => setAsking(false)} action={() => send("accept")}>
            <p>{effect(change)}</p>
            <p>{undoable}</p>
          </Form>
        </Dialog>
      )}
    </section>
  );
}
