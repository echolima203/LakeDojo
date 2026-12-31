import { Cable, Database, Download, FileText, FolderPlus, Pencil, SquareTerminal, Table2, Trash2, Upload, UserRoundCog } from "lucide-react";
import { useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { AccessDialog } from "./access";
import { api, linkHere, messageOf, type User } from "./api";
import { DATABASES, TableIcon, ViewTag } from "./connected";
import { formatSize, NAME_HINT, NAME_RULES, type Schema, type SchemaDetails, type Table, useData } from "./data";
import { moment } from "./jobs";
import { TableHistory } from "./table-history";
import { DeleteDialog, Dialog, ErrorText, Field, Form, TO_TRASH } from "./ui";

const canWrite = (item: { access: Schema["access"] }) => item.access !== "read";

/** The way back up, such as Catalog / sales. */
function Path({ schema }: { schema?: string }) {
  return (
    <p className="path">
      <Link to="/catalog">Catalog</Link>
      {schema && (
        <>
          {" / "}
          <Link to={`/catalog/${schema}`}>{schema}</Link>
        </>
      )}
    </p>
  );
}

function DescriptionDialog({ path, value, onDone }: { path: string; value: string; onDone: (saved: boolean) => void }) {
  return (
    <Dialog title="Description" onClose={() => onDone(false)}>
      <Form
        submit="Save"
        onCancel={() => onDone(false)}
        action={async (values) => {
          await api(path, "PATCH", values);
          onDone(true);
        }}
      >
        <Field label="What is in here?" name="description" defaultValue={value} maxLength={2000} autoFocus />
      </Form>
    </Dialog>
  );
}

export function CatalogPage({ user }: { user: User }) {
  const { data: schemas, error } = useData<Schema[]>("/schemas");
  const connections = useData<{ name: string; kind: string; database: string; owner: string; write_schemas: string[] | null }[]>("/connections");
  const databases = connections.data?.filter((one) => one.kind in DATABASES && !one.write_schemas) ?? [];
  const [creating, setCreating] = useState(false);
  const navigate = useNavigate();
  const editor = user.role !== "viewer";
  const newButton = (
    <button className="primary" onClick={() => setCreating(true)}>
      <FolderPlus size={18} /> New schema
    </button>
  );

  return (
    <>
      <div className="title-row">
        <h1>Catalog</h1>
        {(!!schemas?.length || databases.length > 0) && (
          <div className="buttons">
            {editor && (
              <Link to="/trash" className="button">
                Trash
              </Link>
            )}
            <Link to="/metrics" className="button">
              Agreed metrics
            </Link>
            {editor && !!schemas?.length && (
              <>
                <Link to="/samples" className="button">
                  Sample data
                </Link>
                {newButton}
              </>
            )}
          </div>
        )}
      </div>
      <ErrorText>{error}</ErrorText>
      {schemas?.length === 0 && (
        <section className="empty">
          <Database size={36} />
          <h2>{editor ? "Start with a schema" : "Nothing shared with you yet"}</h2>
          <p className="muted">
            {editor
              ? "A schema is a folder for tables and files. You choose who can see it."
              : "Ask an editor or admin to give you access to a schema."}
          </p>
          {editor && (
            <div className="buttons">
              {newButton}
              <Link to="/samples" className="button">
                Add sample data
              </Link>
            </div>
          )}
        </section>
      )}
      <div className="tiles">
        {schemas?.map((schema) => (
          <Link key={schema.name} to={`/catalog/${schema.name}`} className="card tile">
            <Database size={22} />
            <div>
              <h2>{schema.name}</h2>
              <p>{schema.description || "No description"}</p>
              <small className="muted">
                Owner: {schema.owner}
                {schema.access === "read" && " · read only"}
              </small>
            </div>
          </Link>
        ))}
      </div>
      {databases.length > 0 && (
        <>
          <h2 className="section">Connected databases</h2>
          <p className="muted hint">You read these tables where they are, without a copy.</p>
          <div className="tiles">
            {databases.map((one) => (
              <Link key={one.name} to={`/connected/${one.name}`} className="card tile">
                <Cable size={22} />
                <div>
                  <h2>{one.name}</h2>
                  <p>
                    {DATABASES[one.kind]}, {one.database}
                  </p>
                  <small className="muted">Owner: {one.owner} · read only</small>
                </div>
              </Link>
            ))}
          </div>
        </>
      )}
      {creating && (
        <Dialog title="New schema" onClose={() => setCreating(false)}>
          <Form
            submit="Create schema"
            onCancel={() => setCreating(false)}
            action={async ({ name, description, everyone }) => {
              await api("/schemas", "POST", { name, description, everyone: everyone || null });
              navigate(`/catalog/${name}`);
            }}
          >
            <Field label="Name" name="name" hint={NAME_HINT} autoComplete="off" required autoFocus {...NAME_RULES} />
            <Field label="Description (optional)" name="description" maxLength={2000} autoComplete="off" />
            <fieldset>
              <legend>Who can see it?</legend>
              <label className="choice">
                <input type="radio" name="everyone" value="" defaultChecked />
                <span>
                  Only me and admins
                  <small className="muted">You can share it with chosen people later.</small>
                </span>
              </label>
              <label className="choice">
                <input type="radio" name="everyone" value="read" />
                <span>Everyone can read</span>
              </label>
            </fieldset>
          </Form>
        </Dialog>
      )}
    </>
  );
}

export function SchemaPage() {
  const { schema: name = "" } = useParams();
  const { data: schema, error, reload } = useData<SchemaDetails>(`/schemas/${name}`);
  const [open, setOpen] = useState<"access" | "describe" | "delete" | { file: SchemaDetails["files"][number] }>();
  const [uploadError, setUploadError] = useState("");
  const [uploading, setUploading] = useState("");
  const picker = useRef<HTMLInputElement>(null);
  const navigate = useNavigate();

  async function store(file: File) {
    setUploadError("");
    setUploading(file.name);
    try {
      await api(`/schemas/${name}/files?filename=${encodeURIComponent(file.name)}`, "POST", file);
      reload();
    } catch (e) {
      setUploadError(messageOf(e));
    } finally {
      setUploading("");
    }
  }

  function close(changed: boolean) {
    setOpen(undefined);
    if (changed) reload();
  }

  if (!schema)
    return (
      <>
        <Path />
        <ErrorText>{error}</ErrorText>
      </>
    );
  const writer = canWrite(schema);
  const manager = schema.access === "manage";

  return (
    <>
      <Path />
      <div className="title-row">
        <h1>{schema.name}</h1>
        {manager && (
          <div className="buttons">
            <button onClick={() => setOpen("access")}>
              <UserRoundCog size={18} /> Access
            </button>
            <button className="icon" aria-label="Delete schema" title="Delete schema" onClick={() => setOpen("delete")}>
              <Trash2 size={18} />
            </button>
          </div>
        )}
      </div>
      <p className="about">
        {schema.description || <span className="muted">No description</span>}
        {manager && (
          <button className="link" onClick={() => setOpen("describe")}>
            Edit
          </button>
        )}
      </p>

      <div className="title-row section">
        <h2>Tables and views</h2>
        {writer && (
          <Link to={`/catalog/${name}/new-table`} className="button primary">
            <Table2 size={18} /> New table from a file
          </Link>
        )}
      </div>
      {schema.tables.length === 0 ? (
        <p className="muted">No tables or views yet.</p>
      ) : (
        <ul className="card list">
          {schema.tables.map((table) => (
            <li key={table.name}>
              <TableIcon view={table.view} />
              <Link to={`/catalog/${name}/tables/${table.name}`}>{table.name}</Link>
              <ViewTag view={table.view} />
              <span className="muted grow">{table.description}</span>
            </li>
          ))}
        </ul>
      )}

      <div className="title-row section">
        <h2>Files</h2>
        {writer && (
          <>
            <input
              ref={picker}
              type="file"
              hidden
              aria-label="File to store"
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = "";
                if (file) store(file);
              }}
            />
            <button disabled={!!uploading} onClick={() => picker.current?.click()}>
              <Upload size={18} /> {uploading ? "Uploading…" : "Upload file"}
            </button>
          </>
        )}
      </div>
      <ErrorText>{uploadError}</ErrorText>
      {schema.files.length === 0 ? (
        <p className="muted">No files yet. Any type of file can be kept here.</p>
      ) : (
        <ul className="card list">
          {schema.files.map((file) => (
            <li key={file.id}>
              <FileText size={18} />
              <span className="grow">
                {file.name}
                <small className="muted">
                  {formatSize(file.size)} · {file.uploaded_by}, {new Date(file.uploaded_at).toLocaleDateString()}
                </small>
              </span>
              <a
                className="button icon"
                href={linkHere(`/api/schemas/${name}/files/${file.id}`)}
                aria-label={`Download ${file.name}`}
                title="Download"
                download
              >
                <Download size={18} />
              </a>
              {writer && (
                <button
                  className="icon"
                  aria-label={`Delete ${file.name}`}
                  title="Delete"
                  onClick={() => setOpen({ file })}
                >
                  <Trash2 size={18} />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}

      {open === "access" && (
        <AccessDialog
          name={name}
          path={`/schemas/${name}/access`}
          note={(owner) => `The owner, ${owner}, and admins always have access. Viewers can only read.`}
          onDone={close}
        />
      )}
      {open === "describe" && <DescriptionDialog path={`/schemas/${name}`} value={schema.description} onDone={close} />}
      {open === "delete" && (
        <DeleteDialog
          what={`the schema ${name}`}
          path={`/schemas/${name}`}
          onDone={(deleted) => (deleted ? navigate("/catalog") : setOpen(undefined))}
        />
      )}
      {typeof open === "object" && (
        <DeleteDialog what={open.file.name} path={`/schemas/${name}/files/${open.file.id}`} onDone={close} />
      )}
    </>
  );
}

export function TablePage() {
  const { schema = "", table: name = "" } = useParams();
  const path = `/schemas/${schema}/tables/${name}`;
  const { data: table, error, reload } = useData<Table>(path);
  const [view, setView] = useState<"sample" | "columns" | "history" | "sql">("sample");
  const [open, setOpen] = useState<"describe" | "delete">();
  const navigate = useNavigate();

  if (!table)
    return (
      <>
        <Path schema={schema} />
        <ErrorText>{error}</ErrorText>
      </>
    );
  const kind = table.view ? "view" : "table";

  return (
    <>
      <Path schema={schema} />
      <div className="title-row">
        <h1>
          {table.name} <ViewTag view={!!table.view} />
        </h1>
        <div className="buttons">
          <Link
            to="/sql"
            state={{ text: `SELECT *\nFROM ${schema}.${name}\nLIMIT 100` }}
            className="button"
          >
            <SquareTerminal size={18} /> Query
          </Link>
          {table.view?.sql != null && canWrite(table) && (
            <Link to="/sql" state={{ text: definition(schema, table) }} className="button">
              <Pencil size={18} /> Edit SQL
            </Link>
          )}
          {canWrite(table) && (
            <button className="icon" aria-label={`Delete ${kind}`} title={`Delete ${kind}`} onClick={() => setOpen("delete")}>
              <Trash2 size={18} />
            </button>
          )}
        </div>
      </div>
      <p className="about">
        {table.description || <span className="muted">No description</span>}
        {canWrite(table) && (
          <button className="link" onClick={() => setOpen("describe")}>
            Edit
          </button>
        )}
      </p>
      <p className="muted">
        {table.view
          ? `Made by ${table.view.maker}, ${moment(table.view.changed_at)}. It reads with their rights, so everyone who can open this schema sees its rows. `
          : `${table.row_count!.toLocaleString()} ${table.row_count === 1 ? "row" : "rows"}, `}
        {table.columns.length}{" "}
        {table.columns.length === 1 ? "column" : "columns"}
      </p>
      <div className="switch">
        <button aria-pressed={view === "sample"} onClick={() => setView("sample")}>
          Sample rows
        </button>
        <button aria-pressed={view === "columns"} onClick={() => setView("columns")}>
          Columns
        </button>
        {table.view ? (
          <button aria-pressed={view === "sql"} onClick={() => setView("sql")}>
            SQL
          </button>
        ) : (
          <button aria-pressed={view === "history"} onClick={() => setView("history")}>
            History
          </button>
        )}
      </div>
      {view === "history" ? (
        <TableHistory schema={schema} table={name} canWrite={canWrite(table)} onChanged={reload} />
      ) : view === "sql" && table.view?.sql == null ? (
        <p className="muted">
          Its SQL is shown to people who can read all the tables behind it. You can read what the view gives.
        </p>
      ) : view === "sql" ? (
        <div className="code-block">
          <pre>{definition(schema, table)}</pre>
        </div>
      ) : view === "sample" && table.view ? (
        <RowsOfView path={path} />
      ) : view === "sample" ? (
        <>
          <DataTable columns={table.columns} rows={table.rows} />
          {table.row_count! > table.rows.length && (
            <p className="muted note">Showing {table.rows.length} rows.</p>
          )}
        </>
      ) : (
        <div className="card table">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Type</th>
              </tr>
            </thead>
            <tbody>
              {table.columns.map((column) => (
                <tr key={column.name}>
                  <td>{column.name}</td>
                  <td className="muted">{column.type}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {open === "describe" && (
        <DescriptionDialog
          path={path}
          value={table.description}
          onDone={(saved) => {
            setOpen(undefined);
            if (saved) reload();
          }}
        />
      )}
      {open === "delete" && (
        <DeleteDialog
          what={`the ${kind} ${name}`}
          path={path}
          note={TO_TRASH}
          onDone={(deleted) => (deleted ? navigate(`/catalog/${schema}`) : setOpen(undefined))}
        />
      )}
    </>
  );
}

/** The statement that makes this view. */
function definition(schema: string, { name, view }: Table) {
  const names = view!.names.length ? ` (${view!.names.map((one) => `"${one}"`).join(", ")})` : "";
  return `CREATE OR REPLACE VIEW ${schema}.${name}${names} AS\n${view!.sql}`;
}

/** They come after the page, because the SQL of the view has to run first. */
function RowsOfView({ path }: { path: string }) {
  const { data, error } = useData<Pick<Table, "columns" | "rows">>(`${path}/rows`);
  if (error) return <ErrorText>{error}</ErrorText>;
  if (!data) return <p className="muted">Running the SQL of this view…</p>;
  return (
    <>
      <DataTable {...data} />
      <p className="muted note">
        {data.rows.length < 100 ? `${data.rows.length} ${data.rows.length === 1 ? "row" : "rows"}.` : "The first 100 rows."}
      </p>
    </>
  );
}

export function Rows({ rows, columns }: { rows: Table["rows"]; columns: Table["columns"] }) {
  const numeric = columns.map((column) => column.type.endsWith("number"));
  return rows.map((row, i) => (
    <tr key={i}>
      {row.map((cell, j) => (
        <td key={j} className={numeric[j] ? "number" : undefined}>
          {cell ?? <span className="muted">empty</span>}
        </td>
      ))}
    </tr>
  ));
}

export function DataTable({ columns, rows }: Pick<Table, "columns" | "rows">) {
  return (
    <div className="card table data">
      <table>
        <thead>
          <tr>
            {columns.map((column, i) => (
              <th key={i} className={column.type.endsWith("number") ? "number" : undefined}>
                {column.name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <Rows rows={rows} columns={columns} />
        </tbody>
      </table>
    </div>
  );
}
