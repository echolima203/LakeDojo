import { Cable, CopyPlus, FileText, Pencil, Plus, SquareTerminal, Table2, Trash2, UserRoundCog } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { AccessDialog } from "./access";
import { api, type User } from "./api";
import {
  COSTS,
  topLevel,
  FirstRows,
  QueryLink,
  type RemoteColumn,
  type RemoteTable,
  SchemaGroups,
  TableIcon,
  ViewTag,
} from "./connected";
import { NAME_HINT, NAME_RULES, type Schema, type SchemaDetails, suggestName, useData } from "./data";
import { type Job, useSchedule } from "./jobs";
import { connectionString, readConnectionString } from "./supabase";
import { DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";
import { aboutApi, addressOf, ApiFields, apiSettings, ApiRequests, readAddress } from "./web-api";

type Encryption = "verified" | "required" | "none";

type Kind = "postgresql" | "supabase" | "sqlserver" | "mysql" | "oracle" | "db2" | "hana" | "databricks" | "snowflake" | "bigquery" | "odoo" | "s3" | "azure" | "gcs" | "supabase_storage" | "gdrive" | "sharepoint" | "rest";

type Connection = {
  name: string;
  kind: Kind;
  database: string;
  owner: string;
  access: "read" | "manage";
  /** Where it may write. Null for a connection that reads. */
  write_schemas: string[] | null;
  /** Only admins get these. */
  host?: string;
  port?: number;
  username?: string;
  encryption?: Encryption;
};

const KINDS: Record<Kind, string> = {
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
  s3: "Amazon S3",
  azure: "Azure Blob Storage",
  gcs: "Google Cloud Storage",
  supabase_storage: "Supabase Storage",
  gdrive: "Google Drive and Sheets",
  sharepoint: "SharePoint or OneDrive for Business",
  rest: "Web API (REST)",
};
const PORTS: Partial<Record<Kind, number>> = { postgresql: 5432, sqlserver: 1433, mysql: 3306, oracle: 1521, db2: 50000, hana: 443 };

type Labels = {
  /** Left out when the address is always the same. */
  host?: string;
  hostHint?: string;
  portHint?: string;
  database: string;
  databaseHint?: string;
  databaseOptional?: boolean;
  username: string;
  usernameHint?: string;
  password: string;
  passwordHint?: string;
  encryptionHint?: string;
  /** It is always reached over HTTPS, so there is no port or encryption to choose. */
  web?: boolean;
  /** One field for the server, the port and the encryption, with this example in it. */
  address?: string;
  /** One field for everything but the password, with this example in it. */
  string?: string;
};
const DATABASE: Labels = {
  host: "Server",
  hostHint: "For a database on the computer that runs LakeDojo, use host.docker.internal.",
  database: "Database",
  username: "User name",
  password: "Password",
};
const ORACLE: Labels = {
  ...DATABASE,
  database: "Service name",
  databaseHint: "Such as ORCLPDB1. Ask the administrator of the database for it.",
  encryptionHint: "Many Oracle servers have no encryption on port 1521, and another port with it, such as 2484.",
};
const DB2: Labels = {
  ...DATABASE,
  encryptionHint: "Many Db2 servers have no encryption on port 50000, and another port with it, such as 50001.",
};
const HANA: Labels = {
  ...DATABASE,
  hostHint: "For SAP HANA Cloud, the SQL endpoint without the port, such as 1234abcd.hana.prod-eu10.hanacloud.ondemand.com.",
  portHint: "SAP HANA Cloud: 443. Your own server: 3, the instance number and 15, such as 30015. For a tenant by its name, 13 at the end.",
  database: "Tenant",
  databaseHint: "Only needed with a port that ends in 13. Leave it empty for SAP HANA Cloud.",
  databaseOptional: true,
  encryptionHint: "SAP HANA Cloud needs encryption. Your own server may have none.",
};
const ODOO: Labels = {
  address: "https://mycompany.odoo.com",
  host: "Address",
  hostHint: "As your browser shows it when you use Odoo. For an Odoo on the computer that runs LakeDojo, http://host.docker.internal:8069.",
  database: "Database",
  databaseHint: "You can leave this empty for Odoo Online, and for Odoo 19 or newer with one database.",
  databaseOptional: true,
  username: "User",
  usernameHint: "The email or name that this user signs in to Odoo with.",
  password: "API key",
  passwordHint: "Make one in Odoo, in the preferences of this user under Security. It is stored encrypted, and never shown again.",
};
const SUPABASE: Labels = {
  string: "postgresql://postgres.abcd:[YOUR-PASSWORD]@aws-0-eu-central-1.pooler.supabase.com:5432/postgres",
  host: "Connection string",
  hostHint: "In Supabase, press Connect at the top of your project and copy the one of the Session pooler. Leave [YOUR-PASSWORD] in it as it is.",
  database: "Database",
  username: "User name",
  password: "Database password",
  passwordHint:
    "Not the one that you sign in to Supabase with. You can set a new one there, in the database settings, but then every app that uses the old one stops working. It is stored encrypted, and never shown again.",
};
const OWN: Partial<Record<Kind, Labels>> = { supabase: SUPABASE, oracle: ORACLE, db2: DB2, hana: HANA, odoo: ODOO };
const DATABRICKS: Labels = {
  host: "Address of the workspace",
  hostHint: "As your browser shows it, such as adb-1234567890.12.azuredatabricks.net.",
  database: "Catalog",
  databaseHint: "The top level in Databricks' own catalog, such as main or workspace.",
  username: "HTTP path of the SQL warehouse",
  usernameHint: "On the page of the warehouse, under Connection details. Such as /sql/1.0/warehouses/1234567890abcdef.",
  password: "Access token",
  passwordHint: "Make one in Databricks, in your settings under Developer. It is stored encrypted, and never shown again.",
  web: true,
};
const SNOWFLAKE: Labels = {
  host: "Address of the account",
  hostHint: "Such as myorg-myaccount.snowflakecomputing.com.",
  database: "Database",
  username: "Warehouse",
  usernameHint: "The one that does the work. The smallest size is often enough.",
  password: "Programmatic access token",
  passwordHint:
    "Make one in Snowflake, on the page of the user, for a role that can only read. The user may also need a network policy. It is stored encrypted, and never shown again.",
  web: true,
};
const BIGQUERY: Labels = {
  database: "Project ID",
  databaseHint: "The project with the tables. The queries are paid by the same project.",
  username: "Email of the service account",
  usernameHint: "Give it the roles BigQuery Data Viewer and BigQuery Job User.",
  password: "Key of the service account",
  passwordHint: "Paste the whole JSON file that Google gave you. It is stored encrypted, and never shown again.",
};
const WAREHOUSES: Partial<Record<Kind, Labels>> = { databricks: DATABRICKS, snowflake: SNOWFLAKE, bigquery: BIGQUERY };
/** The kinds that hold files instead of tables. */
const STORAGE: Partial<Record<Kind, Labels>> = {
  s3: {
    host: "Address",
    hostHint: "Change this only for another service that works like S3, such as Cloudflare R2.",
    database: "Bucket and folder",
    databaseHint: "Such as my-bucket/reports. LakeDojo sees nothing outside this folder.",
    username: "Access key ID",
    password: "Secret access key",
  },
  azure: {
    host: "Address",
    hostHint: "Such as myaccount.blob.core.windows.net.",
    database: "Container and folder",
    databaseHint: "Such as my-container/reports. LakeDojo sees nothing outside this folder.",
    username: "Storage account",
    password: "Account key or shared access signature",
  },
  gcs: {
    host: "Address",
    hostHint: "You can leave this as it is.",
    database: "Bucket and folder",
    databaseHint: "Such as my-bucket/reports. LakeDojo sees nothing outside this folder.",
    username: "Access ID of an HMAC key",
    password: "Secret of the HMAC key",
  },
  supabase_storage: {
    address: "https://abcd.supabase.co",
    host: "Address of the project",
    hostHint: "Your project in Supabase shows it as the Project URL.",
    database: "Bucket and folder",
    databaseHint: "Such as reports/2026. LakeDojo sees nothing outside this folder.",
    username: "Access key ID",
    usernameHint: "Make an S3 access key in Supabase, in the settings of Storage.",
    password: "Secret access key",
    passwordHint: "This key opens all buckets of the project. It is stored encrypted, and never shown again.",
  },
  gdrive: {
    database: "Link of the folder",
    databaseHint: "As your browser shows it. The link of one Google Sheet works too.",
    username: "Email of the service account",
    usernameHint: "Share the folder with this address, as Viewer.",
    password: "Key of the service account",
    passwordHint: "Paste the whole JSON file that Google gave you. It is stored encrypted, and never shown again.",
  },
  sharepoint: {
    database: "Address of the folder",
    databaseHint: "As your browser shows it, such as https://company.sharepoint.com/sites/Finance/Shared Documents/Reports.",
    username: "Application ID",
    usernameHint: "Of an app registration in Microsoft Entra that may read this site.",
    password: "Client secret",
  },
};
const HOSTS: Partial<Record<Kind, string>> = {
  s3: "s3.amazonaws.com",
  gcs: "storage.googleapis.com",
  bigquery: "bigquery.googleapis.com",
  gdrive: "www.googleapis.com",
  sharepoint: "graph.microsoft.com",
};

/** The kinds that a job can send tables to. */
const CAN_WRITE: Kind[] = ["postgresql", "supabase"];

const about = (connection: Connection) =>
  connection.kind === "rest" ? KINDS.rest + aboutApi(connection) : KINDS[connection.kind] +
  (connection.database && `, ${connection.kind in STORAGE ? "" : `${topLevel(connection.kind)} `}${connection.database}`);
const fullName = (table: RemoteTable) =>
  table.short === undefined ? `${table.schema}.${table.name}` : [table.schema, table.name].filter(Boolean).join("/");
/** The SQL that reads it. */
const source = (connection: string, table: RemoteTable) =>
  `${table.api ? "remote_api" : table.short === undefined ? "remote_query" : "remote_files"}('${connection}', '${inText(table.sql)}')`;
const keyOf = (table: RemoteTable) => JSON.stringify([table.schema, table.name]);
const inText = (sql: string) => sql.replaceAll("'", "''");

export function ConnectionsPage({ user }: { user: User }) {
  const { data: connections, error } = useData<Connection[]>("/connections");
  const [creating, setCreating] = useState(false);
  const navigate = useNavigate();
  const admin = user.role === "admin";
  const newButton = admin && (
    <button className="primary" onClick={() => setCreating(true)}>
      <Plus size={18} /> New connection
    </button>
  );
  return (
    <>
      {connections?.length === 0 ? (
        <section className="empty">
          <Cable size={36} />
          <h1>Connections</h1>
          <p>
            {admin
              ? "Read the tables of another database or files in the cloud, or copy them here on a schedule. Writing there takes a separate connection, for sending finished tables."
              : "No connection is shared with you yet. Admins make connections and choose who can use them."}
          </p>
          {newButton}
        </section>
      ) : (
        <>
          <div className="title-row">
            <h1>Connections</h1>
            {newButton}
          </div>
          <ErrorText>{error}</ErrorText>
          <div className="tiles">
            {connections?.map((connection) => (
              <Link key={connection.name} to={`/connections/${connection.name}`} className="card tile">
                <Cable size={22} />
                <div>
                  <h2>
                    {connection.name} {connection.write_schemas && <span className="tag">sends tables</span>}
                  </h2>
                  <p>{about(connection)}</p>
                  <small className="muted">Made by {connection.owner}</small>
                </div>
              </Link>
            ))}
          </div>
        </>
      )}
      {creating && (
        <ConnectionDialog
          onDone={(saved) => {
            setCreating(false);
            if (saved) navigate(`/connections/${saved.name}`);
          }}
        />
      )}
    </>
  );
}

function ConnectionDialog({ connection, onDone }: { connection?: Connection; onDone: (saved?: Connection) => void }) {
  const [kind, setKind] = useState<Kind>(connection?.kind ?? "postgresql");
  const [writes, setWrites] = useState(!!connection?.write_schemas);
  const storage = kind in STORAGE;
  const webApi = kind === "rest";
  const canWrite = CAN_WRITE.includes(kind);
  const sending = writes && canWrite;
  const labels = WAREHOUSES[kind] ?? STORAGE[kind] ?? OWN[kind] ?? DATABASE;
  return (
    <Dialog title={connection ? `Change ${connection.name}` : "New connection"} onClose={() => onDone()}>
      <Form
        submit="Test and save"
        onCancel={() => onDone()}
        action={async ({ name, port, password, address, string, schemas, ...values }) => {
          const write_schemas = sending ? [...new Set(schemas.split(",").map((one) => one.trim()).filter(Boolean))] : null;
          if (write_schemas?.length === 0) throw new Error("Enter at least one schema.");
          const fixed = labels.string
            ? readConnectionString(string)
            : labels.address
            ? readAddress(address).server
            : labels.web
              ? { host: values.host.replace(/^\s*https?:\/\//, "").split("/")[0].trim(), encryption: "verified" }
              : labels.host
                ? {}
                : { host: HOSTS[kind], encryption: "verified" };
          const body = webApi
            ? apiSettings({ ...values, address, password })
            : { port: Number(port ?? 443), ...values, ...fixed, password: connection && !password ? null : password, write_schemas };
          onDone(
            await (connection
              ? api<Connection>(`/connections/${connection.name}`, "PUT", body)
              : api<Connection>("/connections", "POST", { ...body, name, kind })),
          );
        }}
      >
        <p className="muted">
          {sending
            ? `Give LakeDojo an account of ${KINDS[kind]} that can only write in the tables you want to fill.`
            : webApi
            ? "A service that answers in JSON or CSV. Give LakeDojo a key that can only read, and only what you want to share."
            : `Give LakeDojo ${storage ? "a key for" : "an account of"} ${KINDS[kind]} that can only read, and only what you want to share.`}
        </p>
        {COSTS[kind] && <p className="notice">{COSTS[kind]}</p>}
        {!connection && (
          <label className="field">
            <b>Kind</b>
            <select value={kind} onChange={(e) => setKind(e.target.value as Kind)} autoFocus>
              {Object.entries(KINDS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        )}
        {!connection && <Field label="Name" name="name" hint={NAME_HINT} autoComplete="off" required {...NAME_RULES} />}
        {!connection && canWrite && (
          <label className="field">
            <b>Use it to</b>
            <select value={writes ? "write" : "read"} onChange={(e) => setWrites(e.target.value === "write")}>
              <option value="read">Read tables. It never writes there</option>
              <option value="write">Send tables with a job. It can write there</option>
            </select>
            <small className="muted">This can't be changed later. To do both, make two connections.</small>
          </label>
        )}
        {sending && (
          <Field
            label="Schemas that it may write in"
            name="schemas"
            defaultValue={connection?.write_schemas?.join(", ") ?? "public"}
            hint="With a comma between them. LakeDojo refuses to write anywhere else."
            autoComplete="off"
            spellCheck={false}
            maxLength={2000}
            required
          />
        )}
        {webApi && <ApiFields settings={connection} />}
        {labels.address && (
          <Field
            key={`address ${kind}`}
            label={labels.host!}
            name="address"
            type="url"
            defaultValue={connection && addressOf({ ...connection, database: "" })}
            placeholder={labels.address}
            hint={labels.hostHint}
            autoComplete="off"
            maxLength={1000}
            required
          />
        )}
        {labels.string && (
          <Field
            label={labels.host!}
            name="string"
            defaultValue={connection && connectionString(connection)}
            placeholder={labels.string}
            hint={labels.hostHint}
            autoComplete="off"
            spellCheck={false}
            maxLength={2000}
            required
          />
        )}
        {kind === "supabase" && sending && (
          <p className="notice">
            The user <code>postgres</code> works, but it can change everything in your project. Better is a user that can
            only write in your final tables. LakeDojo's guide to connections shows how.
          </p>
        )}
        {kind === "supabase" && !sending && (
          <p className="notice">
            The user <code>postgres</code> can also read the accounts and secrets of your project, and so can everyone
            who may use this connection. For more people than yourself, make a user that only reads your own tables.
            LakeDojo's guide to connections shows how.
          </p>
        )}
        {!webApi && labels.host && !labels.address && !labels.string && (
          <>
            <Field
              key={`host ${kind}`}
              label={labels.host}
              name="host"
              defaultValue={connection?.host ?? HOSTS[kind]}
              hint={labels.hostHint}
              autoComplete="off"
              maxLength={255}
              required
            />
            {!labels.web && (
              <Field
                key={kind}
                label="Port"
                name="port"
                type="number"
                min={1}
                max={65535}
                defaultValue={connection?.port ?? PORTS[kind] ?? 443}
                hint={labels.portHint}
                required
              />
            )}
          </>
        )}
        {!webApi && (<>
        {!labels.string && (<>
        <Field
          label={labels.database}
          name="database"
          defaultValue={connection?.database}
          hint={labels.databaseHint}
          autoComplete="off"
          maxLength={1000}
          required={!labels.databaseOptional}
        />
        <Field
          label={labels.username}
          name="username"
          defaultValue={connection?.username}
          hint={labels.usernameHint}
          autoComplete="off"
          maxLength={255}
          required
        />
        </>)}
        <Field
          label={labels.password}
          name="password"
          type="password"
          autoComplete="new-password"
          maxLength={10000}
          hint={
            connection
              ? "Leave empty to keep the saved one."
              : (labels.passwordHint ?? "It is stored encrypted, and never shown again.")
          }
          required={!connection}
        />
        </>)}
        {!webApi && labels.host && !labels.web && !labels.address && !labels.string && (
          <label className="field">
            <b>Encryption</b>
            <select key={kind} name="encryption" defaultValue={connection?.encryption ?? (storage ? "verified" : "required")}>
              <option value="verified">Encrypted, and check the server's certificate</option>
              {!storage && <option value="required">Encrypted</option>}
              <option value="none">Not encrypted, only for your own network</option>
            </select>
            {labels.encryptionHint && <small className="muted">{labels.encryptionHint}</small>}
          </label>
        )}
      </Form>
    </Dialog>
  );
}

export function ConnectionPage({ user }: { user: User }) {
  const { name = "" } = useParams();
  const { data: connection, error, reload } = useData<Connection>(`/connections/${name}`);
  if (connection?.write_schemas) return <SendingPage key={name} connection={connection} reload={reload} />;
  if (connection) return <ReadingPage key={name} user={user} connection={connection} reload={reload} />;
  return (
    <>
      <Path />
      <ErrorText>{error}</ErrorText>
    </>
  );
}

const Path = () => (
  <p className="path">
    <Link to="/connections">Connections</Link>
  </p>
);

type PageProps = { connection: Connection; reload: () => void };

/** The name with the buttons for who manages it, and what they open. */
function Heading({ connection, reload, note }: PageProps & { note: string }) {
  const [open, setOpen] = useState<"edit" | "access" | "delete">();
  const navigate = useNavigate();
  const { name } = connection;
  return (
    <>
      <Path />
      <div className="title-row">
        <h1>{name}</h1>
        {connection.access === "manage" && (
          <div className="buttons">
            <button onClick={() => setOpen("edit")}>
              <Pencil size={18} /> Edit
            </button>
            <button onClick={() => setOpen("access")}>
              <UserRoundCog size={18} /> Access
            </button>
            <button className="icon" aria-label="Delete connection" title="Delete connection" onClick={() => setOpen("delete")}>
              <Trash2 size={18} />
            </button>
          </div>
        )}
      </div>
      {open === "edit" && (
        <ConnectionDialog
          connection={connection}
          onDone={(saved) => {
            setOpen(undefined);
            if (saved) reload();
          }}
        />
      )}
      {open === "access" && (
        <AccessDialog
          name={name}
          path={`/connections/${name}/access`}
          readOnly
          note={() => note}
          onDone={() => setOpen(undefined)}
        />
      )}
      {open === "delete" && (
        <DeleteDialog
          what={`the connection ${name}`}
          path={`/connections/${name}`}
          onDone={(deleted) => (deleted ? navigate("/connections") : setOpen(undefined))}
        />
      )}
    </>
  );
}

/** A connection that is only for sending tables with a job. */
function SendingPage({ connection, reload }: PageProps) {
  const targets = useData<{ schema: string; name: string }[]>(`/connections/${connection.name}/targets`);
  return (
    <>
      <Heading
        connection={connection}
        reload={() => {
          reload();
          targets.reload();
        }}
        note="Admins always have access. Other people can fill and empty all of these tables with their jobs."
      />
      <p className="about">
        {about(connection)}
        {connection.host && ` on ${connection.host}:${connection.port}, as ${connection.username}`}
      </p>
      <p>
        This connection only sends tables, into {connection.write_schemas!.length === 1 ? "the schema" : "the schemas"}{" "}
        <b>{connection.write_schemas!.join(", ")}</b>. In a <Link to="/jobs">job</Link>, add the step "Send a table to
        Postgres". To read from this database, use another connection.
      </p>
      <h2 className="section">Tables that it can fill</h2>
      <ErrorText>{targets.error}</ErrorText>
      {!targets.data && !targets.error && <p className="muted">Asking the database…</p>}
      {targets.data?.length === 0 && (
        <p className="muted">There are none yet. Make a table there, and give this account permission to write in it.</p>
      )}
      {targets.data && targets.data.length > 0 && (
        <ul className="card list">
          {targets.data.map((table) => (
            <li key={`${table.schema}.${table.name}`}>
              <Table2 size={18} />
              <span className="grow">
                {table.schema}.{table.name}
              </span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

function ReadingPage({ user, connection, reload }: PageProps & { user: User }) {
  const { name } = connection;
  const tables = useData<RemoteTable[]>(`/connections/${name}/tables`);
  const [open, setOpen] = useState<"copy" | RemoteTable>();
  const [filter, setFilter] = useState("");
  const [request, setRequest] = useState<RemoteTable>();
  const [chosen, setChosen] = useState<string[]>([]);
  const storage = connection.kind in STORAGE;
  const webApi = connection.kind === "rest";
  const canCopy = user.role !== "viewer";
  const wanted = filter.trim().toLowerCase();
  const shown = tables.data?.filter((table) => fullName(table).toLowerCase().includes(wanted));

  function choose(some: RemoteTable[], on: boolean) {
    const keys = some.map(keyOf);
    setChosen((now) => [...now.filter((key) => !keys.includes(key)), ...(on ? keys : [])]);
  }

  return (
    <>
      <Heading
        connection={connection}
        reload={() => {
          reload();
          tables.reload();
        }}
        note="Admins always have access. Other people can read everything that this account can read."
      />
      <p className="about">
        {about(connection)}
        {connection.host && !webApi &&
          (HOSTS[connection.kind] && !(WAREHOUSES[connection.kind] ?? STORAGE[connection.kind])?.host
            ? `, as ${connection.username}`
            : WAREHOUSES[connection.kind]
              ? ` on ${connection.host}, through ${connection.username}`
            : ` on ${connection.host}:${connection.port}, as ${connection.username}`)}
      </p>
      {COSTS[connection.kind] && (
        <p className="notice">{COSTS[connection.kind]} For a table that you use often, a copy once a day costs less.</p>
      )}

      {webApi && (
        <ApiRequests
          connection={name}
          onCopy={canCopy ? (table, sql) => setRequest({ schema: "", name: table, short: table, sql, api: true }) : undefined}
        />
      )}
      {request && <CopyDialog connection={name} tables={[request]} onClose={() => setRequest(undefined)} />}
      {!webApi && (<>
      <div className="title-row section">
        <h2>{storage ? "Files" : "Tables"}</h2>
        {canCopy && (
          <button className="primary" disabled={chosen.length === 0} onClick={() => setOpen("copy")}>
            <CopyPlus size={18} /> {chosen.length > 0 ? `Copy ${chosen.length} to LakeDojo` : "Copy to LakeDojo"}
          </button>
        )}
      </div>
      {!storage && (
        <p className="muted hint">
          You can read these tables directly, without copying them: they are in the{" "}
          <Link to={`/connected/${name}`}>Catalog</Link>, and in any SQL you write <code>{name}.schema.table</code>.
          {canCopy &&
            " A copy keeps the rows in LakeDojo. That is faster for a table that you use often, and a job can refresh it."}
        </p>
      )}
      <ErrorText>{tables.error}</ErrorText>
      {!tables.data && !tables.error && <p className="muted">{storage ? "Looking in the folder…" : "Asking the database…"}</p>}
      {tables.data?.length === 0 && (
        <p className="muted">
          {storage ? "There are no CSV, JSON, Parquet or Excel files in this folder." : "This account can't read any table."}
        </p>
      )}
      {tables.data && tables.data.length > 0 && !storage && (
        <SchemaGroups
          connection={name}
          tables={tables.data}
          before={(schema, inside) =>
            canCopy && (
              <input
                type="checkbox"
                aria-label={`Choose all shown tables of ${schema}`}
                checked={inside.every((table) => chosen.includes(keyOf(table)))}
                ref={(box) => {
                  if (!box) return;
                  const some = inside.some((table) => chosen.includes(keyOf(table)));
                  box.indeterminate = some && !box.checked;
                }}
                onChange={(e) => choose(inside, e.target.checked)}
              />
            )
          }
          row={(table) => (
            <>
              {canCopy && (
                <input
                  type="checkbox"
                  aria-label={`Choose ${fullName(table)}`}
                  checked={chosen.includes(keyOf(table))}
                  onChange={(e) => choose([table], e.target.checked)}
                />
              )}
              <TableIcon view={table.view} />
              <button className="link grow" onClick={() => setOpen(table)}>
                {table.name}
              </button>
              <ViewTag view={table.view} />
              <QueryLink connection={name} table={table} />
            </>
          )}
        />
      )}
      {tables.data && tables.data.length > 0 && storage && (
        <input
          type="search"
          className="filter"
          aria-label="Find a file"
          placeholder="Find a file"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
      )}
      {storage && shown && shown.length > 0 && (
        <ul className="card list">
          {shown.map((table) => (
            <li key={keyOf(table)}>
              {canCopy && (
                <input
                  type="checkbox"
                  aria-label={`Choose ${fullName(table)}`}
                  checked={chosen.includes(keyOf(table))}
                  onChange={(e) => choose([table], e.target.checked)}
                />
              )}
              {!table.name.startsWith("*") ? <FileText size={18} /> : <Table2 size={18} />}
              <button className="link grow" onClick={() => setOpen(table)}>
                {fullName(table)}
                {table.name.startsWith("*") && <span className="muted"> all as one table</span>}
              </button>
              <Link
                to="/sql"
                state={{ text: `SELECT *\nFROM ${source(name, table)}\nLIMIT 100` }}
                className="button icon"
                aria-label={`Query ${table.name}`}
                title="Query"
              >
                <SquareTerminal size={18} />
              </Link>
            </li>
          ))}
        </ul>
      )}
      {storage && shown?.length === 0 && wanted && <p className="muted">No file has this in its name.</p>}
      </>)}

      {typeof open === "object" && (
        <PreviewDialog
          connection={name}
          table={open}
          slow={connection.kind in COSTS}
          onClose={() => setOpen(undefined)}
        />
      )}
      {open === "copy" && (
        <CopyDialog
          connection={name}
          tables={tables.data!.filter((table) => chosen.includes(keyOf(table)))}
          onClose={() => setOpen(undefined)}
        />
      )}
    </>
  );
}

function PreviewDialog({
  connection,
  table,
  slow,
  onClose,
}: {
  connection: string;
  table: RemoteTable;
  slow: boolean;
  onClose: () => void;
}) {
  return (
    <Dialog title={fullName(table)} onClose={onClose}>
      <FirstRows
        connection={connection}
        place={String(new URLSearchParams({ schema: table.schema, table: table.name }))}
        slow={slow}
      />
      <div className="actions">
        <button onClick={onClose}>Close</button>
      </div>
    </Dialog>
  );
}

/** Two tables with the same name, from different schemas, need different names here. */
function newNames(tables: RemoteTable[]): string[] {
  const short = tables.map((table) => suggestName((table.short ?? table.name).replaceAll(".", "_")));
  return tables.map((table, i) =>
    short.filter((name) => name === short[i]).length > 1
      ? suggestName(`${table.schema}_${table.name}`.replaceAll(".", "_"))
      : short[i],
  );
}

/** Which rows a copy takes: those that are new or changed by this column, with this key. */
type OnlyNew = { by: string; key: string[] };

const quoted = (name: string) => (/^[a-z_][a-z0-9_]*$/i.test(name) ? name : `"${name}"`);

function copySql(target: string, connection: string, table: RemoteTable, onlyNew?: OnlyNew): string {
  const from = source(connection, table);
  if (!onlyNew?.by) return `CREATE OR REPLACE TABLE ${target} AS\nSELECT *\nFROM ${from}`;
  const key = onlyNew.key.map(quoted).join(", ");
  return `COPY INTO ${target}\nFROM ${from}\nNEW ROWS BY ${quoted(onlyNew.by)}\nKEY ${onlyNew.key.length > 1 ? `(${key})` : key}`;
}

/** Asks for one table which columns show what is new. */
function OnlyNewFields(props: {
  connection: string;
  table: RemoteTable;
  value: OnlyNew | undefined;
  onChange: (value: OnlyNew) => void;
}) {
  const { connection, table, value, onChange } = props;
  const place = new URLSearchParams({ schema: table.schema, table: table.name });
  const { data: columns, error } = useData<RemoteColumn[]>(`/connections/${connection}/columns?${place}`);
  const primary = columns?.filter((column) => column.key).map((column) => column.name) ?? [];

  useEffect(() => {
    if (!columns || value) return;
    const times = columns.filter((column) => column.kind === "time");
    const by = times.find((column) => /updat|modif|chang|edit/i.test(column.name))?.name ?? "";
    onChange({ by, key: primary });
  });

  return (
    <fieldset className="only-new">
      <legend>{fullName(table)}</legend>
      {error && <ErrorText>{error}</ErrorText>}
      {columns && value && (
        <>
          <label className="field">
            <span>Column that shows what is new</span>
            <select value={value.by} onChange={(e) => onChange({ ...value, by: e.target.value })}>
              <option value="">None, copy all rows each time</option>
              {columns
                .filter((column) => column.kind !== "other")
                .map((column) => (
                  <option key={column.name}>{column.name}</option>
                ))}
            </select>
          </label>
          {value.by && (
            <label className="field">
              <span>Key</span>
              <select
                value={JSON.stringify(value.key)}
                onChange={(e) => onChange({ ...value, key: JSON.parse(e.target.value) })}
                required
              >
                {primary.length === 0 && <option value="[]">Choose a column</option>}
                {primary.length > 1 && <option value={JSON.stringify(primary)}>{primary.join(", ")}</option>}
                {columns.map((column) => (
                  <option key={column.name} value={JSON.stringify([column.name])}>
                    {column.name}
                  </option>
                ))}
              </select>
            </label>
          )}
        </>
      )}
    </fieldset>
  );
}

/** Makes a notebook with one SQL cell for each table, and a job that runs it. */
function CopyDialog({ connection, tables, onClose }: { connection: string; tables: RemoteTable[]; onClose: () => void }) {
  const schemas = useData<Schema[]>("/schemas");
  const usable = schemas.data?.filter((schema) => schema.access !== "read") ?? [];
  const [picked, setPicked] = useState("");
  const schema = picked || usable[0]?.name;
  const schedule = useSchedule();
  const navigate = useNavigate();
  const names = newNames(tables);
  const files = tables[0].short !== undefined;
  const [onlyNew, setOnlyNew] = useState(false);
  const [columns, setColumns] = useState<Record<string, OnlyNew>>({});

  return (
    <Dialog
      title={
        tables.length === 1
          ? `Copy ${tables[0].name}`
          : `Copy ${tables.length} ${files ? "files" : "tables"}`
      }
      onClose={onClose}
    >
      {schemas.data && usable.length === 0 ? (
        <>
          <p>
            First make a schema in the <Link to="/catalog">catalog</Link>, where the copies can go.
          </p>
          <div className="actions">
            <button onClick={onClose}>Close</button>
          </div>
        </>
      ) : (
        <Form
          submit="Copy"
          onCancel={onClose}
          action={async (values) => {
            const open = onlyNew && tables.find((table) => {
              const chosen = columns[keyOf(table)];
              return !chosen || (chosen.by && chosen.key.length === 0);
            });
            if (open && !columns[keyOf(open)]) throw new Error(`The columns of ${fullName(open)} are not known yet.`);
            if (open) throw new Error(`Choose the key of ${fullName(open)}, a column that is different in every row.`);
            if (new Set(names).size < names.length) throw new Error("Two of these tables would get the same name.");
            const cells = tables.map((table, i) => ({
              id: `copy${i + 1}`,
              type: "sql",
              name: "",
              source: copySql(
                `${schema}.${names[i]}`,
                connection,
                table,
                onlyNew ? columns[keyOf(table)] : undefined,
              ),
            }));
            const body = { ...schedule.read(values), name: values.name };
            const notebook = await api<{ id: number }>("/items", "POST", {
              kind: "notebook",
              name: values.name,
              content: JSON.stringify({ cells }),
            });
            const job = await api<Job>("/jobs", "POST", { ...body, steps: [notebook.id] });
            await api(`/jobs/${job.id}/runs`, "POST");
            navigate(`/jobs/${job.id}`);
          }}
        >
          <Field
            label="Name"
            name="name"
            defaultValue={`Copy from ${connection}`}
            maxLength={200}
            hint="For the job, and for the notebook with its SQL. You can change both later."
            autoComplete="off"
            required
          />
          <label className="field">
            <b>Into the schema</b>
            <select value={schema} onChange={(e) => setPicked(e.target.value)} required>
              {usable.map((one) => (
                <option key={one.name}>{one.name}</option>
              ))}
            </select>
          </label>
          {schema && <Targets schema={schema} names={names} onlyNew={onlyNew} />}
          {!files && (
            <fieldset>
              <legend>Rows to copy each time</legend>
              <label className="choice">
                <input type="radio" name="rows" checked={!onlyNew} onChange={() => setOnlyNew(false)} />
                <span>
                  All rows
                  <small className="muted">Each run replaces the copy with all the rows of that moment.</small>
                </span>
              </label>
              <label className="choice">
                <input type="radio" name="rows" checked={onlyNew} onChange={() => setOnlyNew(true)} />
                <span>
                  Only new or changed rows
                  <small className="muted">
                    Best for large tables. The first run copies everything. Rows deleted in the source stay in the copy.
                  </small>
                </span>
              </label>
            </fieldset>
          )}
          {onlyNew && (
            <>
              <p className="muted note">
                Choose a time that changes with every change of the row. A number that grows, such as an id, only finds
                new rows. The key is a column that is different in every row.
              </p>
              {tables.map((table) => (
                <OnlyNewFields
                  key={keyOf(table)}
                  connection={connection}
                  table={table}
                  value={columns[keyOf(table)]}
                  onChange={(value) => setColumns((old) => ({ ...old, [keyOf(table)]: value }))}
                />
              ))}
            </>
          )}
          {schedule.fields}
          <p className="muted note">
            It also runs once now.{files && " Each run replaces the copies with all the rows of that moment."}
          </p>
        </Form>
      )}
    </Dialog>
  );
}

function Targets({ schema, names, onlyNew }: { schema: string; names: string[]; onlyNew: boolean }) {
  const { data } = useData<SchemaDetails>(`/schemas/${schema}`);
  const replaced = names.filter((name) => data?.tables.some((table) => table.name === name));
  return (
    <>
      <p className="muted">New tables: {names.map((name) => `${schema}.${name}`).join(", ")}</p>
      {replaced.length > 0 && (
        <p role="alert" className="error">
          {schema} already has {replaced.join(", ")}.{" "}
          {onlyNew
            ? "New rows are added to it, or replace the ones with the same key."
            : "The copy replaces what is in it now."}
        </p>
      )}
    </>
  );
}
