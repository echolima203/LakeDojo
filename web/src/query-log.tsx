import { useEffect, useRef, useState } from "react";
import { api, messageOf, type User } from "./api";
import { useData } from "./data";
import { formatSeconds } from "./results";
import { ErrorText } from "./ui";

type Settings = { enabled: boolean; at: string | null; person: string | null; days: number };
type Logged = {
  id: string;
  person: string;
  /** Null when the workspace was deleted. */
  workspace: string | null;
  source: keyof typeof SOURCES;
  status: keyof typeof STATUS;
  started_at: string;
  seconds: number | null;
  /** Null for a private query. */
  name: string | null;
  sql: string | null;
};
type Page = { queries: Logged[]; more: boolean };

const SOURCES = {
  sql: "SQL editor",
  notebook: "Notebook",
  dashboard: "Dashboard",
  app: "App",
  job: "Job",
  alert: "Alert",
  shifu: "Shifu",
  metric: "Metric or example",
  api: "API",
};
const STATUS = { done: "Done", failed: "Failed", stopped: "Stopped", running: "Running" };
const ALL = { person: "", workspace: "", source: "", status: "" };

/** For admins: who ran which query, without what is in private ones. */
export function QueryLogPage({ user }: { user: User }) {
  const settings = useData<Settings>("/query-log/settings");
  const people = useData<{ id: number; name: string }[]>("/users");
  const [asked, setAsked] = useState(ALL);
  const [shown, setShown] = useState<Page>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // An answer to an earlier choice of filters must not come after a newer one.
  const turn = useRef(0);

  async function load(filters: typeof ALL, after?: Page) {
    const mine = ++turn.current;
    const last = after?.queries.at(-1);
    const given = Object.entries(filters).filter(([, value]) => value);
    if (last) given.push(["before", last.started_at], ["before_id", last.id]);
    setBusy(true);
    try {
      const page = await api<Page>(`/query-log?${new URLSearchParams(given)}`);
      if (mine !== turn.current) return;
      setShown({ queries: [...(after?.queries ?? []), ...page.queries], more: page.more });
      setError("");
    } catch (e) {
      if (mine === turn.current) setError(messageOf(e));
    } finally {
      if (mine === turn.current) setBusy(false);
    }
  }
  useEffect(() => {
    load(asked);
  }, [asked]);

  async function turnOn(enabled: boolean) {
    try {
      await api("/query-log/settings", "PUT", { enabled });
      settings.reload();
      await load(asked);
    } catch (e) {
      setError(messageOf(e));
    }
  }

  const choose = (name: keyof typeof ALL, label: string, options: [string | number, string][]) => (
    <label>
      {label}
      <select value={asked[name]} onChange={(e) => setAsked({ ...asked, [name]: e.target.value })}>
        <option value="">All</option>
        {options.map(([value, text]) => (
          <option key={value} value={value}>
            {text}
          </option>
        ))}
      </select>
    </label>
  );
  const now = settings.data;
  const filtered = Object.values(asked).some(Boolean);

  return (
    <>
      <div className="title-row">
        <h1>Query log</h1>
        {now && (
          <div className="buttons">
            <button onClick={() => load(asked)} disabled={busy}>
              Refresh
            </button>
            <button className={now.enabled ? undefined : "primary"} onClick={() => turnOn(!now.enabled)}>
              {now.enabled ? "Turn off" : "Turn on"}
            </button>
          </div>
        )}
      </div>
      <p className="muted about">
        Who ran a query, when, from where and how it ended, in every workspace. The SQL of private queries is not in
        the log. You only see it for saved queries that everyone in their workspace can read.
      </p>
      <ErrorText>{error || settings.error || people.error}</ErrorText>
      {now && (
        <p className="log-state">
          <span className={`tag status ${now.enabled ? "done" : "stopped"}`}>{now.enabled ? "On" : "Off"}</span>{" "}
          <span className="muted">
            {now.at && `Turned ${now.enabled ? "on" : "off"} by ${now.person}, ${new Date(now.at).toLocaleString()}. `}
            {now.enabled ? "" : "New queries are not logged. "}
            What is in the log is deleted after {now.days} days.
          </span>
        </p>
      )}
      <div className="filters filter-box">
        {choose("person", "Person", (people.data ?? []).map((one) => [one.id, one.name]))}
        {choose("workspace", "Workspace", user.workspaces.map((one) => [one.id, one.name]))}
        {choose("source", "From", Object.entries(SOURCES))}
        {choose("status", "Result", Object.entries(STATUS))}
      </div>
      {shown?.queries.length === 0 && (
        <p className="muted">{filtered ? "No query in the log fits these filters." : "Nothing is in the log yet."}</p>
      )}
      {shown && shown.queries.length > 0 && (
        <>
          <div className="card table data">
            <table>
              <thead>
                <tr>
                  <th>Started</th>
                  <th>Person</th>
                  <th>Workspace</th>
                  <th>From</th>
                  <th>Result</th>
                  <th className="number">Time</th>
                  <th>Query</th>
                </tr>
              </thead>
              <tbody>
                {shown.queries.map((one) => (
                  <tr key={one.id}>
                    <td>{new Date(one.started_at).toLocaleString()}</td>
                    <td>{one.person}</td>
                    <td>{one.workspace ?? <span className="muted">Deleted</span>}</td>
                    <td>{SOURCES[one.source]}</td>
                    <td>
                      <span className={`tag status ${one.status}`}>{STATUS[one.status]}</span>
                    </td>
                    <td className="number">{one.seconds === null ? "" : formatSeconds(one.seconds)}</td>
                    <td>
                      {one.sql === null ? (
                        <span className="muted">Private</span>
                      ) : (
                        <details className="logged-sql">
                          <summary>{one.name}</summary>
                          <pre>{one.sql}</pre>
                        </details>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {shown.more && (
            <p className="note">
              <button disabled={busy} onClick={() => load(asked, shown)}>
                Show older
              </button>
            </p>
          )}
        </>
      )}
    </>
  );
}
