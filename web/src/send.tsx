import { Send as SendIcon } from "lucide-react";
import { useState } from "react";
import { type Schema, type SchemaDetails, useData } from "./data";
import { ErrorText } from "./ui";

/** A step of a job that sends a table to another PostgreSQL database. */
export type Send = {
  from_schema: string;
  from_table: string;
  /** Null when the connection was deleted. */
  connection: string | null;
  to_schema: string;
  to_table: string;
  mode: "replace" | "update";
  key: string[];
};
type Target = { schema: string; name: string };

export const sendName = (send: Send) =>
  `${send.from_schema}.${send.from_table} to ${send.connection ?? "a deleted connection"}.${send.to_schema}.${send.to_table}`;
export const sendMode = (send: Send) =>
  send.mode === "replace" ? "Replaces all rows" : `Updates and adds rows by ${send.key.join(", ")}`;

const EMPTY: Send = { from_schema: "", from_table: "", connection: "", to_schema: "", to_table: "", mode: "replace", key: [] };

/** The fields of one such step. It stands inside the form of the job, so it has no form of its own. */
export function SendFields({ send, onDone }: { send?: Send; onDone: (send?: Send) => void }) {
  const [now, setNow] = useState<Send>(send ?? EMPTY);
  const change = (part: Partial<Send>) => setNow({ ...now, ...part });
  const schemas = useData<Schema[]>("/schemas");
  const connections = useData<{ name: string; write_schemas: string[] | null }[]>("/connections");
  const writable = connections.data?.filter((one) => one.write_schemas) ?? [];
  const connection = writable.find((one) => one.name === now.connection)?.name;
  const ready =
    now.from_table && connection && now.to_table && (now.mode === "replace" || now.key.length > 0);

  return (
    <fieldset className="send">
      <legend>Send a table to Postgres</legend>
      <ErrorText>{schemas.error ?? connections.error}</ErrorText>
      {connections.data && writable.length === 0 && (
        <p className="notice">
          This needs a connection that may write. An admin makes one under Connections, separate from those that read.
        </p>
      )}
      <div className="pair">
        <label className="field">
          <b>Schema in LakeDojo</b>
          <select value={now.from_schema} onChange={(e) => change({ from_schema: e.target.value, from_table: "" })}>
            <option value="">Choose…</option>
            {schemas.data?.map((schema) => <option key={schema.name}>{schema.name}</option>)}
          </select>
        </label>
        <TableField key={now.from_schema} schema={now.from_schema} value={now.from_table} onChange={(from_table) => change({ from_table })} />
      </div>
      <label className="field">
        <b>Connection</b>
        <select
          value={connection ?? ""}
          onChange={(e) => change({ connection: e.target.value, to_schema: "", to_table: "", key: [] })}
        >
          <option value="">Choose…</option>
          {writable.map((one) => <option key={one.name}>{one.name}</option>)}
        </select>
      </label>
      {connection && <TargetFields key={connection} connection={connection} send={now} onChange={change} />}
      <div className="actions">
        <button type="button" onClick={() => onDone()}>
          Cancel
        </button>
        <button type="button" className="primary" disabled={!ready} onClick={() => onDone(now)}>
          <SendIcon size={16} /> {send ? "Change step" : "Add step"}
        </button>
      </div>
    </fieldset>
  );
}

function TableField({ schema, value, onChange }: { schema: string; value: string; onChange: (table: string) => void }) {
  return (
    <label className="field">
      <b>Table</b>
      {schema ? (
        <Tables schema={schema} value={value} onChange={onChange} />
      ) : (
        <select disabled>
          <option>Choose a schema first</option>
        </select>
      )}
    </label>
  );
}

function Tables({ schema, value, onChange }: { schema: string; value: string; onChange: (table: string) => void }) {
  const { data, error } = useData<SchemaDetails>(`/schemas/${schema}`);
  // A table that the job makes later can be missing now.
  const names = data?.tables.map((table) => table.name) ?? [];
  return (
    <>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Choose…</option>
        {(value && !names.includes(value) ? [value, ...names] : names).map((name) => <option key={name}>{name}</option>)}
      </select>
      <ErrorText>{error}</ErrorText>
    </>
  );
}

function TargetFields(props: { connection: string; send: Send; onChange: (part: Partial<Send>) => void }) {
  const { connection, send, onChange } = props;
  const targets = useData<Target[]>(`/connections/${connection}/targets`);
  const chosen = send.to_table ? JSON.stringify([send.to_schema, send.to_table]) : "";
  const known = targets.data?.map((one) => JSON.stringify([one.schema, one.name])) ?? [];
  return (
    <>
      <label className="field">
        <b>Table there</b>
        <select
          value={chosen}
          onChange={(e) => {
            const [to_schema, to_table] = e.target.value ? JSON.parse(e.target.value) : ["", ""];
            onChange({ to_schema, to_table, key: [] });
          }}
        >
          <option value="">{targets.data || targets.error ? "Choose…" : "Asking the database…"}</option>
          {(chosen && !known.includes(chosen) ? [chosen, ...known] : known).map((one) => (
            <option key={one} value={one}>
              {JSON.parse(one).join(".")}
            </option>
          ))}
        </select>
        <small className="muted">It must be there already, with the same columns. LakeDojo only fills it.</small>
      </label>
      <ErrorText>{targets.error}</ErrorText>
      {targets.data?.length === 0 && (
        <p className="muted">This account can't write in any table of the schemas that the connection lists.</p>
      )}
      <label className="field">
        <b>What happens to the rows there</b>
        <select value={send.mode} onChange={(e) => onChange({ mode: e.target.value as Send["mode"], key: [] })}>
          <option value="replace">Replace all rows</option>
          <option value="update">Update existing rows and add new ones</option>
        </select>
        <small className="muted">
          {send.mode === "replace"
            ? "All old rows go, also when the LakeDojo table is empty."
            : "Rows that are only there stay as they are."}
        </small>
      </label>
      {send.mode === "update" && send.to_table && (
        <KeyFields key={chosen} connection={connection} send={send} onChange={(key) => onChange({ key })} />
      )}
    </>
  );
}

function KeyFields(props: { connection: string; send: Send; onChange: (key: string[]) => void }) {
  const { connection, send, onChange } = props;
  const place = new URLSearchParams({ schema: send.to_schema, table: send.to_table });
  const { data, error } = useData<{ name: string; type: string; key: boolean }[]>(
    `/connections/${connection}/target-columns?${place}`,
  );
  return (
    <div className="field" role="group" aria-label="Key">
      <b>Key</b>
      <small className="muted">The columns that together are different in every row, such as the id.</small>
      <ErrorText>{error}</ErrorText>
      {data?.map((column) => (
        <label key={column.name} className="choice">
          <input
            type="checkbox"
            checked={send.key.includes(column.name)}
            onChange={(e) =>
              onChange(e.target.checked ? [...send.key, column.name] : send.key.filter((one) => one !== column.name))
            }
          />
          <span>
            {column.name} <span className="muted">{column.type}</span> {column.key && <span className="tag">primary key</span>}
          </span>
        </label>
      ))}
    </div>
  );
}
