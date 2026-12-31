import { ChevronRight, CopyPlus, Eye, SquareTerminal, Table2 } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router";
import { api, messageOf } from "./api";
import { DataTable } from "./catalog";
import { type Table, useData } from "./data";
import { ErrorText } from "./ui";

/** In a storage this is a file, or all files of one kind in a folder. "schema" is that folder. */
export type RemoteTable = { schema: string; name: string; sql: string; short?: string; view?: boolean; api?: boolean };
export type RemoteColumn = { name: string; type: string; kind: "time" | "number" | "other"; key: boolean };

/** The kinds of connections that hold tables, whose tables have a name in any SQL. */
export const DATABASES: Record<string, string> = {
  postgresql: "PostgreSQL",
  supabase: "Supabase",
  sqlserver: "SQL Server",
  mysql: "MySQL or MariaDB",
  oracle: "Oracle",
  db2: "IBM Db2",
  hana: "SAP HANA",
  databricks: "Databricks",
  snowflake: "Snowflake",
  bigquery: "Google BigQuery",
  odoo: "Odoo",
};
/** The kinds where every query costs money, and why. */
export const COSTS: Record<string, string> = {
  databricks:
    "Databricks charges for the time that its SQL warehouse runs. Every query, preview and copy starts it. Looking at the list of tables doesn't.",
  snowflake:
    "Snowflake charges for the time that its warehouse runs. Every query, preview and copy starts it. Looking at the list of tables doesn't.",
  bigquery:
    "Google charges for the size of the columns that a query or a copy reads, also with a LIMIT. The list of tables and the first rows of a table are free.",
};
/** What the top level is called there. */
export const topLevel = (kind: string) => ({ oracle: "service", databricks: "catalog", bigquery: "project" })[kind] ?? "database";

type Connected = { name: string; kind: string; database: string; owner: string; write_schemas: string[] | null };

/** Words that can't stand alone as a name in SQL. */
const RESERVED =
  /^(all|and|any|array|as|asc|at|both|case|cast|check|column|constraint|create|default|desc|distinct|do|else|end|except|false|fetch|for|foreign|from|grant|group|having|in|initially|intersect|into|join|lateral|leading|left|limit|not|null|offset|on|only|or|order|placing|primary|qualify|references|returning|right|select|show|some|symmetric|table|then|to|trailing|true|union|unique|unpivot|using|variadic|when|where|window|with)$/i;

/** A name as it goes into the SQL. */
export const inSql = (name: string) =>
  /^[a-z_][a-z0-9_]*$/i.test(name) && !RESERVED.test(name) ? name : `"${name.replaceAll('"', '""')}"`;
export const pathOf = (connection: string, table: Pick<RemoteTable, "schema" | "name">) =>
  [connection, table.schema, table.name].map(inSql).join(".");
export const tableLink = (connection: string, table: Pick<RemoteTable, "schema" | "name">) =>
  `/connected/${connection}/tables/${encodeURIComponent(table.schema)}/${encodeURIComponent(table.name)}`;

export function QueryLink({ connection, table }: { connection: string; table: RemoteTable }) {
  return (
    <Link
      to="/sql"
      state={{ text: `SELECT *\nFROM ${pathOf(connection, table)}\nLIMIT 100` }}
      className="button icon"
      aria-label={`Query ${table.name}`}
      title="Query"
    >
      <SquareTerminal size={18} />
    </Link>
  );
}

/** The server sends no more than this. A list this long is not complete. */
export const MOST_TABLES = 5000;

export function bySchema<T extends RemoteTable>(tables: T[]): [string, T[]][] {
  const found = new Map<string, T[]>();
  for (const table of tables) {
    const inside = found.get(table.schema);
    if (inside) inside.push(table);
    else found.set(table.schema, [table]);
  }
  return [...found];
}

/** The tables with all words of the text in their name. Only the server can search in a list that is cut. */
export function useFound<T extends RemoteTable>(connection: string, tables: T[], text: string) {
  const wanted = text.trim().toLowerCase();
  const cut = tables.length >= MOST_TABLES;
  const [more, setMore] = useState<{ wanted: string; tables: RemoteTable[]; error?: string }>();
  useEffect(() => {
    if (!cut || !wanted) return;
    let current = true;
    const timer = setTimeout(() => {
      const words = new URLSearchParams({ known: "true", words: wanted });
      api<RemoteTable[]>(`/connections/${connection}/tables?${words}`).then(
        (tables) => current && setMore({ wanted, tables }),
        (e) => current && setMore({ wanted, tables: [], error: messageOf(e) }),
      );
    }, 250);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [connection, cut, wanted]);
  const found = useMemo<(T | RemoteTable)[]>(() => {
    if (!wanted) return tables;
    if (cut && more?.wanted === wanted) return more.tables;
    const words = wanted.split(/\s+/);
    return tables.filter((table) => {
      const name = `${table.schema}.${table.name}`.toLowerCase();
      return words.every((word) => name.includes(word));
    });
  }, [tables, cut, wanted, more]);
  const answered = more?.wanted === wanted;
  return {
    found,
    wanted,
    cut,
    searching: cut && !!wanted && !answered,
    error: cut && wanted && answered ? more?.error : undefined,
  };
}

/** The tables of a database, one group for each schema, with a box to find one. */
export function SchemaGroups(props: {
  connection: string;
  tables: RemoteTable[];
  /** What stands before the name of a schema. */
  before?: (schema: string, tables: RemoteTable[]) => ReactNode;
  row: (table: RemoteTable) => ReactNode;
}) {
  const [text, setText] = useState("");
  const { found, wanted, cut, searching, error } = useFound(props.connection, props.tables, text);
  const groups = useMemo(() => bySchema(found), [found]);
  const [opened, setOpened] = useState<Record<string, boolean>>({});
  // What someone opened or closed starts again with another search.
  useEffect(() => setOpened({}), [wanted]);
  const few = props.tables.length <= 30 || groups.length === 1;

  return (
    <>
      <input
        type="search"
        className="filter"
        aria-label="Find a table"
        placeholder="Find a table or schema"
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <ErrorText>{error}</ErrorText>
      {searching ? (
        <p className="muted">Searching all tables…</p>
      ) : groups.length === 0 ? (
        !error && <p className="muted">No table has this in its name.</p>
      ) : (
        cut &&
        (!wanted || found.length >= MOST_TABLES) && (
          <p className="muted">
            There are too many tables to show, so this is only a part of them.{" "}
            {wanted ? "Type more to see fewer." : "The box above searches in all of them."}
          </p>
        )
      )}
      <div className="groups">
        {groups.map(([schema, tables]) => {
          const open = opened[schema] ?? (few || (!!wanted && found.length <= 500));
          return (
            <details
              key={schema}
              className="card"
              open={open}
              onToggle={(e) => {
                const now = e.currentTarget.open;
                if (now !== open) setOpened((all) => ({ ...all, [schema]: now }));
              }}
            >
              <summary>
                <ChevronRight size={18} />
                {props.before?.(schema, tables)}
                <b>{schema}</b>
                <span className="muted">
                  {cut && !wanted
                    ? `${tables.length} shown`
                    : tables.length === 1
                      ? "1 table"
                      : `${tables.length} tables`}
                </span>
              </summary>
              {open && (
                <ul className="list">
                  {tables.map((table) => (
                    <li key={table.name}>{props.row(table)}</li>
                  ))}
                </ul>
              )}
            </details>
          );
        })}
      </div>
    </>
  );
}

export const TableIcon = ({ view }: { view?: boolean }) => (view ? <Eye size={18} /> : <Table2 size={18} />);
export const ViewTag = ({ view }: { view?: boolean }) => (view ? <span className="tag">view</span> : null);

function ConnectedPath({ name, schema }: { name?: string; schema?: string }) {
  return (
    <p className="path">
      <Link to="/catalog">Catalog</Link>
      {name && (
        <>
          {" / "}
          <Link to={`/connected/${name}`}>{name}</Link>
          {schema && ` / ${schema}`}
        </>
      )}
    </p>
  );
}

/** One connected database in the Catalog. */
export function ConnectedPage() {
  const { name = "" } = useParams();
  const { data: connection, error } = useData<Connected>(`/connections/${name}`);
  const tables = useData<RemoteTable[]>(`/connections/${name}/tables`);
  return (
    <>
      <ConnectedPath />
      <div className="title-row">
        <h1>{name}</h1>
        {connection && (
          <Link to={`/connections/${name}`} className="button">
            Connection
          </Link>
        )}
      </div>
      <ErrorText>{error}</ErrorText>
      {connection && (
        <>
          <p className="about">
            {DATABASES[connection.kind]}
            {connection.database && `, ${topLevel(connection.kind)} ${connection.database}`}. You read these tables where they are, without a copy. In any SQL, write{" "}
            <code>{inSql(name)}.schema.table</code>.
          </p>
          {COSTS[connection.kind] && <p className="notice">{COSTS[connection.kind]}</p>}
          <h2 className="section">Tables</h2>
          <ErrorText>{tables.error}</ErrorText>
          {!tables.data && !tables.error && <p className="muted">Asking the database…</p>}
          {tables.data?.length === 0 && <p className="muted">This account can't read any table.</p>}
          {tables.data && tables.data.length > 0 && (
            <SchemaGroups
              connection={name}
              tables={tables.data}
              row={(table) => (
                <>
                  <TableIcon view={table.view} />
                  <Link className="grow" to={tableLink(name, table)}>
                    {table.name}
                  </Link>
                  <ViewTag view={table.view} />
                  <QueryLink connection={name} table={table} />
                </>
              )}
            />
          )}
        </>
      )}
    </>
  );
}

/** One table of a connected database. */
export function ConnectedTablePage() {
  const params = useParams();
  const { name = "" } = params;
  const table = { schema: params.schema ?? "", name: params.table ?? "" };
  const { data: connection, error } = useData<Connected>(`/connections/${name}`);
  const place = `schema=${encodeURIComponent(table.schema)}&table=${encodeURIComponent(table.name)}`;
  const columns = useData<RemoteColumn[]>(`/connections/${name}/columns?${place}`);
  // Where a look at the rows can cost money, it waits for a click.
  const [asked, setAsked] = useState("");
  const paid = connection !== undefined && connection.kind in COSTS;
  const missing = columns.data?.length === 0;
  return (
    <>
      <ConnectedPath name={name} schema={table.schema} />
      <div className="title-row">
        <h1>{table.name}</h1>
        <div className="buttons">
          <Link
            to="/sql"
            state={{ text: `SELECT *\nFROM ${pathOf(name, table)}\nLIMIT 100` }}
            className="button primary"
          >
            <SquareTerminal size={18} /> Query
          </Link>
          <Link to={`/connections/${name}`} className="button">
            <CopyPlus size={18} /> Copy to LakeDojo
          </Link>
        </div>
      </div>
      <p className="about">
        In SQL: <code>{pathOf(name, table)}</code>
      </p>
      <ErrorText>{error ?? columns.error}</ErrorText>
      {missing && <p className="muted">This table does not exist, or the account of the connection can't read it.</p>}
      {columns.data && !missing && (
        <>
          <h2 className="section">Columns</h2>
          <div className="card table">
            <table>
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Type</th>
                </tr>
              </thead>
              <tbody>
                {columns.data.map((column) => (
                  <tr key={column.name}>
                    <td>
                      {column.name} {column.key && <span className="tag">key</span>}
                    </td>
                    <td className="muted">{column.type}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {connection && columns.data && !missing && (
        <>
          <h2 className="section">First rows</h2>
          {paid && asked !== place ? (
            <p>
              <button onClick={() => setAsked(place)}>Show the first rows</button>{" "}
              <span className="muted">This starts the SQL warehouse, which costs money.</span>
            </p>
          ) : (
            <FirstRows connection={name} place={place} slow={paid} />
          )}
        </>
      )}
    </>
  );
}

export function FirstRows({ connection, place, slow }: { connection: string; place: string; slow: boolean }) {
  const { data, error } = useData<Pick<Table, "columns" | "rows">>(`/connections/${connection}/preview?${place}`);
  return (
    <>
      <ErrorText>{error}</ErrorText>
      {!data && !error && (
        <p className="muted">Reading…{slow && " A warehouse that sleeps can need some time to start."}</p>
      )}
      {data && (
        <div className="preview">
          <DataTable {...data} />
          <p className="muted note">{data.rows.length === 50 ? "The first 50 rows." : "All rows."}</p>
        </div>
      )}
    </>
  );
}

// Beside the editors

export type ConnectedTree = {
  connection: string;
  tables?: (RemoteTable & { columns?: { name: string; type: string }[] })[];
  error?: string;
}[];

/** The databases that this person may use. Their tables come a little later. */
export function useConnected() {
  const [tree, setTree] = useState<ConnectedTree>([]);
  useEffect(() => {
    let current = true;
    const set = (name: string, more: Partial<ConnectedTree[number]>) =>
      current && setTree((all) => all.map((one) => (one.connection === name ? { ...one, ...more } : one)));
    api<Connected[]>("/connections").then(
      (all) => {
        const names = all.filter((one) => one.kind in DATABASES && !one.write_schemas).map((one) => one.name);
        if (current) setTree(names.map((connection) => ({ connection })));
        for (const name of names)
          api<RemoteTable[]>(`/connections/${name}/tables?known=true`).then(
            (tables) => set(name, { tables }),
            (e) => set(name, { error: String(e?.message ?? e) }),
          );
      },
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, []);

  const loadColumns = useCallback(async (connection: string, table: RemoteTable) => {
    const place = new URLSearchParams({ schema: table.schema, table: table.name });
    const columns = await api<RemoteColumn[]>(`/connections/${connection}/columns?${place}`).catch(() => undefined);
    if (!columns) return;
    setTree((all) =>
      all.map((one) =>
        one.connection === connection
          ? {
              ...one,
              // A table that someone searched for may not be in the list yet.
              tables: [
                ...(one.tables ?? []).filter((t) => t.schema !== table.schema || t.name !== table.name),
                { ...table, columns },
              ].sort((a, b) => a.schema.localeCompare(b.schema) || a.name.localeCompare(b.name)),
            }
          : one,
      ),
    );
  }, []);
  return { connected: tree, loadConnectedColumns: loadColumns };
}
