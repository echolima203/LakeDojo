import { ArrowLeft, History, SquareTerminal } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api } from "./api";
import { DataTable } from "./catalog";
import { type Column, useData } from "./data";
import { Dialog, ErrorText, Form } from "./ui";

type Version = {
  id: string;
  at: string;
  action: string;
  rows: number | null;
  person: string | null;
  /** For a restore, the moment of the version that came back. */
  detail: string | null;
};
type Versions = { versions: Version[]; more: boolean; keep_days: number | null };
type OldRows = Version & { columns: Column[]; row_count: number; sample: (string | null)[][] };

const ACTIONS: Record<string, string> = {
  create: "Created",
  replace: "Replaced",
  insert: "Rows added",
  update: "Rows changed",
  delete: "Rows deleted",
  copy: "New rows copied",
  upload: "Made from a file",
  sample: "Added as a sample",
  undo: "Change by Shifu undone",
  tidy: "Oldest version that was kept",
};
const moment = (time: string) => new Date(time).toLocaleString([], { dateStyle: "medium", timeStyle: "medium" });
const rowsOf = (count: number) => `${count.toLocaleString()} ${count === 1 ? "row" : "rows"}`;

const what = (version: Version) =>
  version.action === "restore" && version.detail
    ? `Went back to ${moment(version.detail)}`
    : (ACTIONS[version.action] ?? "Changed");

/** The tab of a table with its versions. */
export function TableHistory({
  schema,
  table,
  canWrite,
  onChanged,
}: {
  schema: string;
  table: string;
  canWrite: boolean;
  onChanged: () => void;
}) {
  const path = `/schemas/${schema}/tables/${table}/versions`;
  const { data, error, reload } = useData<Versions>(path);
  const [seen, setSeen] = useState<Version>();
  const [back, setBack] = useState<Version>();
  if (!data) return error ? <ErrorText>{error}</ErrorText> : <p className="muted">Loading…</p>;
  const newest = data.versions[0]?.id;

  return (
    <>
      {seen ? (
        <OldVersion
          path={`${path}/${seen.id}`}
          version={seen}
          sql={`SELECT *\nFROM ${schema}.${table} AT (VERSION => ${seen.id})\nLIMIT 100`}
          onBack={() => setSeen(undefined)}
          onRestore={canWrite && seen.id !== newest ? () => setBack(seen) : undefined}
        />
      ) : data.versions.length === 0 ? (
        <p className="muted">This table never had a row, so there are no versions yet.</p>
      ) : (
        <>
          <ul className="card list">
            {data.versions.map((version) => (
              <li key={version.id}>
                <span className="grow">
                  <strong>{what(version)}</strong>
                  {version.id === newest && <span className="muted"> (now)</span>}
                  <small className="muted">
                    {[moment(version.at), version.person, version.rows === null ? null : rowsOf(version.rows)]
                      .filter(Boolean)
                      .join(" · ")}
                  </small>
                </span>
                {version.id !== newest && (
                  <>
                    <button onClick={() => setSeen(version)}>See rows</button>
                    {canWrite && (
                      <button onClick={() => setBack(version)}>
                        <History size={16} /> Restore
                      </button>
                    )}
                  </>
                )}
              </li>
            ))}
          </ul>
          <p className="muted note">
            {data.more && `These are the newest ${data.versions.length}. `}
            {data.keep_days
              ? `Versions older than ${data.keep_days} ${data.keep_days === 1 ? "day" : "days"} are deleted.`
              : "All versions are kept."}
          </p>
        </>
      )}
      {back && (
        <Dialog title={`Go back to ${moment(back.at)}?`} onClose={() => setBack(undefined)}>
          <Form
            submit="Restore"
            onCancel={() => setBack(undefined)}
            action={async () => {
              await api(`${path}/${back.id}/restore`, "POST");
              setBack(undefined);
              setSeen(undefined);
              reload();
              onChanged();
            }}
          >
            <p>
              {schema}.{table} gets the rows and columns of that moment again
              {back.rows !== null && `, ${rowsOf(back.rows)}`}. How it is now stays in the history, so you can also undo
              this.
            </p>
          </Form>
        </Dialog>
      )}
    </>
  );
}

function OldVersion({
  path,
  version,
  sql,
  onBack,
  onRestore,
}: {
  path: string;
  version: Version;
  sql: string;
  onBack: () => void;
  onRestore?: () => void;
}) {
  const { data, error } = useData<OldRows>(path);
  return (
    <>
      <div className="title-row">
        <h2>The table on {moment(version.at)}</h2>
        <div className="buttons">
          <button onClick={onBack}>
            <ArrowLeft size={18} /> All versions
          </button>
          <Link to="/sql" state={{ text: sql }} className="button">
            <SquareTerminal size={18} /> Query
          </Link>
          {onRestore && (
            <button onClick={onRestore}>
              <History size={18} /> Restore
            </button>
          )}
        </div>
      </div>
      <ErrorText>{error}</ErrorText>
      {data && (
        <>
          <DataTable columns={data.columns} rows={data.sample} />
          <p className="muted note">
            {data.row_count > data.sample.length
              ? `Showing ${data.sample.length} of ${rowsOf(data.row_count)}.`
              : `${rowsOf(data.row_count)}.`}
          </p>
        </>
      )}
    </>
  );
}

const CHOICES = [7, 30, 90, 365];

/** For admins, on the page of the backups. */
export function KeepVersions() {
  const { data, error } = useData<{ keep_days: number | null }>("/table-history/settings");
  const [saved, setSaved] = useState(false);
  if (!data) return <ErrorText>{error}</ErrorText>;
  const choices = data.keep_days && !CHOICES.includes(data.keep_days) ? [...CHOICES, data.keep_days] : CHOICES;
  return (
    <>
      <h2 className="section">Older versions of tables</h2>
      <div className="card pad" onChange={() => setSaved(false)}>
        <Form
          submit="Save"
          action={async ({ days }) => {
            await api("/table-history/settings", "PUT", { keep_days: Number(days) || null });
            setSaved(true);
          }}
        >
          <label className="field">
            <span>Keep them for</span>
            <select name="days" defaultValue={data.keep_days ?? ""}>
              <option value="">Always</option>
              {choices.map((days) => (
                <option key={days} value={days}>
                  {days} days
                </option>
              ))}
            </select>
            <small className="muted">
              Every change to a table keeps how it was before, and that takes space. Once a day, LakeDojo deletes the
              versions that are older than this. They can't come back.
            </small>
          </label>
          {saved && <p className="muted">Saved.</p>}
        </Form>
      </div>
    </>
  );
}
