import { Square } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { Link } from "react-router";
import { api } from "./api";
import { formatSize, useData } from "./data";
import { moment } from "./jobs";
import { Dialog, ErrorText, Form } from "./ui";

type Part = { ok: boolean; problem?: string };
type Memory = { memory?: { used?: number; most?: number | null } };
type Running = {
  kind: keyof typeof KINDS;
  id: string;
  person: string | null;
  seconds: number;
  language: "python" | "rust" | null;
  /** Of a notebook: whether a cell runs now. */
  busy: boolean | null;
  for_job: boolean;
  memory: number | null;
};
type Status = {
  parts: {
    engine: Part & { version: string; busy: number; most: number };
    database: Part & { version?: string; size?: number };
    storage: Part & { schemas?: number };
    notebooks: Part & Memory;
    apps: Part & Memory & { most?: number };
    disk: Part & { free: number; total: number; virtual: boolean };
  };
  backup: string | null;
  running: Running[];
};

const KINDS = { query: "Query", job: "Job", notebook: "Notebook", app: "App" };
const STOPPING = {
  query: "The person sees that an admin stopped it.",
  job: "The steps that are left won't run. It runs again at its next time.",
  notebook: "Its variables are lost, so the person has to run the cells again.",
  app: "It starts again when someone opens it.",
};

const count = (n: number, one: string, more = `${one}s`) => `${n} ${n === 1 ? one : more}`;
const memoryOf = ({ memory }: Memory) =>
  memory?.used && `${formatSize(memory.used)}${memory.most ? ` of ${formatSize(memory.most)}` : ""} memory`;

function lasted(seconds: number) {
  if (seconds < 60) return `${Math.floor(seconds)} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  return `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min`;
}

function what(one: Running) {
  if (one.kind === "query") return one.for_job ? "Query of a job" : "Query";
  if (one.kind !== "notebook") return KINDS[one.kind];
  return `Notebook, ${one.language === "rust" ? "Rust" : "Python"}${one.busy ? "" : ", waiting"}`;
}

/** For admins: whether everything works, and what runs now. */
export function StatusPage() {
  const { data, error, reload } = useData<Status>("/status-page");
  const [stopping, setStopping] = useState<Running>();
  useEffect(() => {
    // Only after an answer, which takes a while when a part doesn't work.
    const timer = setInterval(() => document.hidden || reload(), 5000);
    return () => clearInterval(timer);
  }, [data, error, reload]);
  const of = (kind: Running["kind"]) => data?.running.filter((one) => one.kind === kind).length ?? 0;

  return (
    <>
      <h1>Status</h1>
      <ErrorText>{error}</ErrorText>
      {!data && !error && <p className="muted">Asking every part…</p>}
      {data && (
        <>
          <div className="card table data">
            <table>
              <thead>
                <tr>
                  <th>Part</th>
                  <th>Now</th>
                  <th>Details</th>
                </tr>
              </thead>
              <tbody>
                <Row name="Query engine" part={data.parts.engine}>
                  {data.parts.engine.version} · {data.parts.engine.busy} of {data.parts.engine.most} places in use
                </Row>
                <Row name="Database" part={data.parts.database}>
                  {data.parts.database.version} · {formatSize(data.parts.database.size ?? 0)}
                </Row>
                <Row name="Storage" part={data.parts.storage}>
                  {count(data.parts.storage.schemas ?? 0, "schema")}
                </Row>
                <Row name="Notebooks" part={data.parts.notebooks}>
                  {[count(of("notebook"), "running", "running"), memoryOf(data.parts.notebooks)].filter(Boolean).join(" · ")}
                </Row>
                <Row name="Apps" part={data.parts.apps}>
                  {[`${of("app")} of ${data.parts.apps.most} running`, memoryOf(data.parts.apps)].filter(Boolean).join(" · ")}
                </Row>
                <Row name="Disk" part={data.parts.disk} bad="Almost full">
                  {formatSize(data.parts.disk.free)} free of {formatSize(data.parts.disk.total)}
                  {data.parts.disk.virtual && (
                    <small className="muted">
                      This is Docker's own disk. The computer itself can have less free space, so check that too.
                    </small>
                  )}
                </Row>
                <tr>
                  <td>Last backup</td>
                  <td>
                    <span className={`tag status ${data.backup ? "done" : "raised"}`}>{data.backup ? "Made" : "None"}</span>
                  </td>
                  <td>
                    {data.backup && `${moment(data.backup)} · `}
                    <Link to="/backups">Backups</Link>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <h2 className="section">Running now</h2>
          <p className="muted hint">You see whose it is, but not what is in it, because that can be private.</p>
          {data.running.length === 0 ? (
            <p>Nothing.</p>
          ) : (
            <div className="card table data">
              <table>
                <thead>
                  <tr>
                    <th>What</th>
                    <th>Person</th>
                    <th className="number">For</th>
                    <th className="number">Memory</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {data.running.map((one) => (
                    <tr key={`${one.kind} ${one.id} ${one.language}`}>
                      <td>{what(one)}</td>
                      <td>{one.person}</td>
                      <td className="number">{lasted(one.seconds)}</td>
                      <td className="number">{one.memory !== null && formatSize(one.memory)}</td>
                      <td className="number">
                        <button className="icon" title="Stop" aria-label={`Stop ${what(one)}`} onClick={() => setStopping(one)}>
                          <Square size={16} />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
      {stopping && (
        <Dialog title={`Stop this ${KINDS[stopping.kind].toLowerCase()}?`} onClose={() => setStopping(undefined)}>
          <Form
            submit="Stop"
            onCancel={() => setStopping(undefined)}
            action={async () => {
              await api(`/status-page/${stopping.kind}/${stopping.id}`, "DELETE");
              setStopping(undefined);
              setTimeout(reload, 1000); // most things have ended by then
            }}
          >
            <p>{STOPPING[stopping.kind]}</p>
          </Form>
        </Dialog>
      )}
    </>
  );
}

function Row({ name, part, bad = "Doesn't work", children }: { name: string; part: Part; bad?: string; children: ReactNode }) {
  return (
    <tr>
      <td>{name}</td>
      <td>
        <span className={`tag status ${part.ok ? "done" : "failed"}`}>{part.ok ? "Fine" : bad}</span>
      </td>
      <td className={part.problem && "run-error"}>{part.problem ?? children}</td>
    </tr>
  );
}
