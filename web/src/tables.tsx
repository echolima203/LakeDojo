import type { SQLNamespace } from "@codemirror/lang-sql";
import { Cable, ChevronRight, Plus } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { api } from "./api";
import { bySchema, type ConnectedTree, inSql, pathOf, type RemoteTable, TableIcon, useConnected, useFound } from "./connected";
import type { Column, Schema, SchemaDetails, Table } from "./data";

type Tree = { schema: string; tables: { name: string; view?: boolean; columns?: Column[] }[] }[];

/** The tables this person can use, for the list on the left and for suggestions while typing. */
export function useTables() {
  const [tree, setTree] = useState<Tree>();
  const [turn, setTurn] = useState(0);
  useEffect(() => {
    let current = true;
    async function load() {
      const schemas = await api<Schema[]>("/schemas");
      const details = await Promise.all(schemas.map((s) => api<SchemaDetails>(`/schemas/${s.name}`).catch(() => null)));
      const found = details.filter((d) => d !== null).map((d) => ({ schema: d.name, tables: d.tables }));
      if (current) setTree(found);
    }
    load().catch(() => current && setTree([]));
    return () => {
      current = false;
    };
  }, [turn]);

  const loadColumns = useCallback(async (schema: string, name: string) => {
    const table = await api<Table>(`/schemas/${schema}/tables/${name}`).catch(() => undefined);
    if (!table) return;
    setTree((tree) =>
      tree?.map((s) =>
        s.schema === schema
          ? { ...s, tables: s.tables.map((t) => (t.name === name ? { ...t, columns: table.columns } : t)) }
          : s,
      ),
    );
  }, []);

  const { connected, loadConnectedColumns } = useConnected();
  const tables = useMemo<SQLNamespace>(() => {
    const names: Record<string, SQLNamespace> = {};
    for (const { connection, tables } of connected) {
      const schemas: Record<string, Record<string, string[]>> = {};
      for (const t of tables ?? []) (schemas[t.schema] ??= {})[t.name] = (t.columns ?? []).map((c) => c.name);
      names[connection] = schemas;
    }
    for (const s of tree ?? [])
      names[s.schema] = Object.fromEntries(s.tables.map((t) => [t.name, (t.columns ?? []).map((c) => c.name)]));
    return names;
  }, [tree, connected]);
  return { tree, tables, reload: () => setTurn((n) => n + 1), loadColumns, connected, loadConnectedColumns };
}

export function TableTree({
  tree,
  onOpen,
  onPick,
}: {
  tree?: Tree;
  onOpen: (schema: string, table: string) => void;
  onPick: (name: string) => void;
}) {
  if (!tree) return null;
  if (tree.length === 0)
    return (
      <p className="muted">
        No tables yet. <Link to="/catalog">Open the catalog</Link>
      </p>
    );
  return tree.map(({ schema, tables }) => (
    <details key={schema} open={tree.length <= 5}>
      <summary>
        <ChevronRight size={16} /> <b>{schema}</b>
      </summary>
      {tables.length === 0 && <p className="muted">No tables</p>}
      {tables.map((table) => (
        <details
          key={table.name}
          onToggle={(event) => {
            if (event.currentTarget.open && !table.columns) onOpen(schema, table.name);
          }}
        >
          <summary>
            <ChevronRight size={16} /> <TableIcon view={table.view} /> <span className="grow">{table.name}</span>
            <button
              className="icon"
              title="Add to the query"
              aria-label={`Add ${schema}.${table.name} to the query`}
              onClick={(event) => {
                event.preventDefault();
                onPick(`${schema}.${table.name}`);
              }}
            >
              <Plus size={16} />
            </button>
          </summary>
          <ul>
            {table.columns?.map((column) => (
              <li key={column.name}>
                <span className="grow">{column.name}</span> <span className="muted">{column.type}</span>
              </li>
            ))}
          </ul>
        </details>
      ))}
    </details>
  ));
}

/** The same for the databases that are connected. */
export function ConnectedTableTree({
  connected,
  onOpen,
  onPick,
}: {
  connected: ConnectedTree;
  onOpen: (connection: string, table: RemoteTable) => void;
  onPick: (name: string) => void;
}) {
  return connected.map(({ connection, tables, error }) => (
    <Branch
      key={connection}
      name={
        <>
          <Cable size={16} /> <b>{connection}</b>
        </>
      }
    >
      {error ? (
        <p className="muted">{error}</p>
      ) : !tables ? (
        <p className="muted">Asking the database…</p>
      ) : tables.length === 0 ? (
        <p className="muted">No tables</p>
      ) : (
        <ConnectedSchemas
          connection={connection}
          tables={tables}
          onOpen={(table) => onOpen(connection, table)}
          onPick={onPick}
        />
      )}
    </Branch>
  ));
}

function ConnectedSchemas({
  connection,
  tables,
  onOpen,
  onPick,
}: {
  connection: string;
  tables: NonNullable<ConnectedTree[number]["tables"]>;
  onOpen: (table: RemoteTable) => void;
  onPick: (name: string) => void;
}) {
  const [text, setText] = useState("");
  const { found, wanted, cut, searching, error } = useFound(connection, tables, text);
  const schemas = useMemo(() => bySchema(found), [found]);
  const columnsOf = (table: RemoteTable) =>
    tables.find((t) => t.schema === table.schema && t.name === table.name)?.columns;
  return (
    <>
      {tables.length > 30 && (
        <input
          type="search"
          className="filter"
          aria-label={`Find a table in ${connection}`}
          placeholder={cut ? "Search all tables" : "Find a table"}
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
      )}
      {(error || searching || schemas.length === 0) && (
        <p className="muted">{error ?? (searching ? "Searching…" : "No table has this in its name.")}</p>
      )}
      {schemas.map(([schema, inside]) => (
        <Branch key={`${schema} ${!!wanted}`} name={<b>{schema}</b>} opened={!!wanted && found.length <= 100}>
          {inside.map((table) => (
            <Branch
              key={table.name}
              onOpen={() => columnsOf(table) || onOpen(table)}
              name={
                <>
                  <TableIcon view={table.view} /> <span className="grow">{table.name}</span>
                  <button
                    className="icon"
                    title="Add to the query"
                    aria-label={`Add ${connection}.${schema}.${table.name} to the query`}
                    onClick={(event) => {
                      event.preventDefault();
                      onPick(pathOf(connection, table));
                    }}
                  >
                    <Plus size={16} />
                  </button>
                </>
              }
            >
              <Columns of={() => columnsOf(table)} />
            </Branch>
          ))}
        </Branch>
      ))}
    </>
  );
}

const Columns = ({ of }: { of: () => { name: string; type: string }[] | undefined }) => (
  <ul>
    {of()?.map((column) => (
      <li key={column.name}>
        <span className="grow">{inSql(column.name)}</span> <span className="muted">{column.type}</span>
      </li>
    ))}
  </ul>
);

/** Draws what is inside only when it is open, because a database can have thousands of tables. */
function Branch({
  name,
  onOpen,
  opened = false,
  children,
}: {
  name: ReactNode;
  onOpen?: () => void;
  opened?: boolean;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(opened);
  return (
    <details
      open={open}
      onToggle={(event) => {
        if (event.target !== event.currentTarget) return;
        setOpen(event.currentTarget.open);
        if (event.currentTarget.open) onOpen?.();
      }}
    >
      <summary>
        <ChevronRight size={16} /> {name}
      </summary>
      {open && children}
    </details>
  );
}
