import { CopyPlus, SquareTerminal } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router";
import { DataTable } from "./catalog";
import { type Table, useData } from "./data";
import { ErrorText, Field } from "./ui";

/** How a web API wants to know who asks. The server reads these words in the user name. */
const WAYS = {
  bearer: "Token (Bearer)",
  header: "Key in a header",
  query: "Key in the address",
  basic: "User name and password",
  oauth: "Client ID and secret (OAuth 2)",
  none: "No sign-in",
};
type Way = keyof typeof WAYS;

type Settings = { host?: string; port?: number; database: string; username?: string; encryption?: string };

export const addressOf = ({ host, port, database, encryption }: Settings) => {
  const scheme = encryption === "none" ? "http" : "https";
  const usual = port === (scheme === "http" ? 80 : 443);
  return `${scheme}://${host}${usual ? "" : `:${port}`}${database && `/${database.replace(/^\/+/, "")}`}`;
};

export const aboutApi = (settings: Settings) =>
  settings.host ? ` at ${addressOf(settings)}, ${WAYS[(settings.username ?? "").split(" ")[0] as Way]?.toLowerCase()}` : "";

/** The fields that only a web API has. */
export function ApiFields({ settings }: { settings?: Settings }) {
  const [first = "bearer", ...more] = settings?.username?.split(" ") ?? [];
  const [way, setWay] = useState(first as Way);
  const old = way === first ? more : [];
  return (
    <>
      <Field
        label="Address"
        name="address"
        type="url"
        defaultValue={settings && addressOf(settings)}
        placeholder="https://api.example.com/v2"
        hint="The part that all addresses of this service start with. LakeDojo never asks anything outside it."
        autoComplete="off"
        maxLength={1000}
        required
      />
      <label className="field">
        <b>Sign-in</b>
        <select name="way" value={way} onChange={(e) => setWay(e.target.value as Way)}>
          {Object.entries(WAYS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <small className="muted">The documentation of the service says which one it needs.</small>
      </label>
      {way !== "none" && way !== "bearer" && (
        <Field
          key={way}
          label={
            { header: "Name of the header", query: "Name of the parameter", basic: "User name", oauth: "Client ID" }[way]
          }
          name="who"
          defaultValue={(way === "oauth" ? old[0] : old.join(" ")) || { header: "X-API-Key", query: "api_key" }[way as string]}
          pattern={way === "basic" ? undefined : "\\S+"}
          title={way === "basic" ? undefined : "Without spaces"}
          autoComplete="off"
          maxLength={200}
          required
        />
      )}
      {way === "oauth" && (
        <>
          <Field
            label="Address that gives the token"
            name="token_address"
            type="url"
            defaultValue={old[1]}
            placeholder="https://login.example.com/oauth/token"
            autoComplete="off"
            maxLength={500}
            required
          />
          <Field label="Scope" name="scope" defaultValue={old.slice(2).join(" ")} hint="Only if the service asks for it." autoComplete="off" maxLength={300} />
        </>
      )}
      {way !== "none" && (
        <Field
          label={{ bearer: "Token", header: "Key", query: "Key", basic: "Password", oauth: "Client secret" }[way]}
          name="password"
          type="password"
          autoComplete="new-password"
          maxLength={10000}
          hint={settings ? "Leave empty to keep the saved one." : "It is stored encrypted, and never shown again."}
          required={!settings}
        />
      )}
    </>
  );
}

/** The server, the port and the encryption that belong to an address. */
export function readAddress(address: string) {
  const url = new URL(address.trim());
  if (!/^https?:$/.test(url.protocol) || url.username) throw new Error("Enter an address that starts with https://.");
  const secure = url.protocol === "https:";
  return {
    url,
    server: { host: url.hostname, port: Number(url.port || (secure ? 443 : 80)), encryption: secure ? "verified" : "none" },
  };
}

/** What the fields above mean for the server. */
export function apiSettings(values: Record<string, string>) {
  const { url, server } = readAddress(values.address);
  if (url.search || url.hash) throw new Error("Enter an address without a ? or # in it.");
  const parts = [values.way, values.who?.trim(), values.token_address?.trim(), values.scope?.trim()];
  return {
    ...server,
    database: decodeURIComponent(url.pathname).replace(/^\/+|\/+$/g, ""),
    username: parts.filter(Boolean).join(" "),
    password: values.way === "none" ? "" : values.password || null,
  };
}

/** A path, and what LakeDojo can't see by itself, as remote_api takes them. */
type Request = { path: string; rows: string; paging: string; parameter: string; place: string };
const EMPTY: Request = { path: "", rows: "", paging: "", parameter: "", place: "" };

function written({ path, rows, paging, parameter, place }: Request): string {
  const lines = [path.trim()];
  if (rows.trim()) lines.push(`rows: ${rows.trim()}`);
  if (paging === "next") lines.push(`next: ${place.trim()} as ${parameter.trim()}`);
  else if (paging) lines.push(`${paging}: ${parameter.trim()}`);
  return lines.join("\n");
}

/** Asks a web API for one path, to see what comes back before it goes into a query or a copy. */
export function ApiRequests({
  connection,
  onCopy,
}: {
  connection: string;
  onCopy?: (name: string, query: string) => void;
}) {
  const [request, setRequest] = useState(EMPTY);
  const [asked, setAsked] = useState<{ query: string; turn: number }>();
  const set = (change: Partial<Request>) => setRequest((old) => ({ ...old, ...change }));
  function ask(event: FormEvent) {
    event.preventDefault();
    setAsked({ query: written(request), turn: (asked?.turn ?? 0) + 1 });
  }
  const name = asked?.query.split(/[?\n]/)[0].split("/").filter(Boolean).at(-1) ?? "";
  const text = asked && `SELECT *\nFROM remote_api('${connection}', '${asked.query.replaceAll("'", "''")}')`;
  return (
    <>
      <form className="api-request" onSubmit={ask}>
        <Field
          label="Path"
          name="path"
          value={request.path}
          onChange={(e) => set({ path: e.target.value })}
          placeholder="/orders?status=open"
          hint="What comes after the address of the connection. LakeDojo only reads."
          autoComplete="off"
          spellCheck={false}
          maxLength={5000}
          required
        />
        <details>
          <summary>If rows are missing</summary>
          <p className="muted note">
            LakeDojo finds the rows and the next pages by itself for most services. If it gets it wrong, look in the
            documentation of the service and say it here.
          </p>
          <Field
            label="Where the rows are"
            name="rows"
            value={request.rows}
            onChange={(e) => set({ rows: e.target.value })}
            placeholder="data.orders"
            hint="The names on the way to the list, with a dot between them."
            autoComplete="off"
            spellCheck={false}
          />
          <label className="field">
            <b>Next pages</b>
            <select value={request.paging} onChange={(e) => set({ paging: e.target.value })}>
              <option value="">Find them, or there is only one</option>
              <option value="page">Count the pages: 1, 2, 3…</option>
              <option value="offset">Count the rows: 0, 100, 200…</option>
              <option value="next">Take a value from the answer</option>
            </select>
          </label>
          {request.paging && (
            <Field
              label="Name of the parameter in the address"
              name="parameter"
              value={request.parameter}
              onChange={(e) => set({ parameter: e.target.value })}
              placeholder={{ page: "page", offset: "offset", next: "cursor" }[request.paging]}
              autoComplete="off"
              spellCheck={false}
              required
            />
          )}
          {request.paging === "next" && (
            <Field
              label="Where the value is"
              name="place"
              value={request.place}
              onChange={(e) => set({ place: e.target.value })}
              placeholder="meta.next_cursor"
              hint="Or last.id, for the id of the last row."
              autoComplete="off"
              spellCheck={false}
              required
            />
          )}
        </details>
        <div>
          <button className="primary">Show the first rows</button>
        </div>
      </form>
      {asked && (
        <>
          <div className="title-row section">
            <h2>First rows</h2>
            <div className="buttons">
              <Link to="/sql" state={{ text }} className="button">
                <SquareTerminal size={18} /> Query
              </Link>
              {onCopy && (
                <button onClick={() => onCopy(name || connection, asked.query)}>
                  <CopyPlus size={18} /> Copy to LakeDojo
                </button>
              )}
            </div>
          </div>
          <Answer key={asked.turn} connection={connection} query={asked.query} />
        </>
      )}
    </>
  );
}

function Answer({ connection, query }: { connection: string; query: string }) {
  const { data, error } = useData<Pick<Table, "columns" | "rows">>(
    `/connections/${connection}/try?${new URLSearchParams({ path: query })}`,
  );
  if (!data) return error ? <ErrorText>{error}</ErrorText> : <p className="muted">Asking the service…</p>;
  return (
    <div className="preview">
      <DataTable {...data} />
      <p className="muted note">{data.rows.length === 50 ? "The first 50 rows." : "All rows."}</p>
    </div>
  );
}
