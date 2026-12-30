import { CopyPlus, Play, Plus, Save, Square, Star, UserRoundPlus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";
import { AccessDialog } from "./access";
import { useBeside } from "./beside";
import { api, messageOf, type User } from "./api";
import { ResultRows } from "./chart-view";
import { CodeEditor, type Editor } from "./code-editor";
import { type Folder, type Item, type SavedItem, useData } from "./data";
import { formatRows, formatSeconds, READS, type Result, stepsText, summary } from "./results";
import { Agree } from "./output";
import { ShifuPanel } from "./shifu";
import { ConnectedTableTree, TableTree, useTables } from "./tables";
import { Dialog, ErrorText, Field, Form, ShifuFace } from "./ui";
import { VersionsButton } from "./versions";
import { FolderField, ItemPath } from "./workspace";

type Run = {
  id: string;
  person: string;
  status: Result["status"] | "running";
  error: string | null;
  row_count: number | null;
  started_at: string;
  seconds: number | null;
  sql: string;
};

/** Text that is not saved yet, kept until the browser tab is closed. */
type Draft = { text: string; version?: number };

export default function SqlPage({ user }: { user: User }) {
  const { id } = useParams();
  // A new key gives each query its own editor and results.
  return id ? <SavedQueryPage key={id} id={id} user={user} /> : <QueryEditor key="new" user={user} />;
}

function SavedQueryPage({ id, user }: { id: string; user: User }) {
  const { data, error, reload } = useData<SavedItem>(`/items/${id}`);
  if (data) return <QueryEditor key={data.version} item={data} user={user} onRestored={reload} />;
  return (
    <>
      <ErrorText>{error}</ErrorText>
      {error && (
        <p className="note">
          <Link to="/workspace">Go to your workspace</Link>
        </p>
      )}
    </>
  );
}

function newId(): string {
  // crypto.randomUUID is missing when LakeDojo is opened over plain http on a network.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

function readDraft(key: string): Draft | undefined {
  try {
    return JSON.parse(sessionStorage.getItem(key) ?? "") as Draft;
  } catch {
    return undefined;
  }
}

function QueryEditor({
  item: opened,
  user,
  onRestored,
}: {
  item?: SavedItem;
  user: User;
  onRestored?: () => void;
}) {
  const draftKey = `lakedojo-draft:${user.id}:${opened?.id ?? "new"}`;
  const [draft] = useState(() => readDraft(draftKey));
  const [item, setItem] = useState(opened);
  const [text, setText] = useState(draft?.text ?? opened?.content ?? "");
  // The version this text started from, so the server can tell when someone else changed it.
  const [version, setVersion] = useState(draft?.version ?? opened?.version);
  const [result, setResult] = useState<Result>();
  const [running, setRunning] = useState<string>();
  const [error, setError] = useState("");
  const [tab, setTab] = useState<"results" | "history">("results");
  const [dialog, setDialog] = useState<"save" | "share">();
  const beside = useBeside();
  const [request, setRequest] = useState<string>();
  const editor = useRef<Editor>(null);
  /** What ran last. A yes to questions for an AI model is about that, not about what is typed since. */
  const asked = useRef("");
  const navigate = useNavigate();
  const location = useLocation();
  const { tree, tables, reload, loadColumns, connected, loadConnectedColumns } = useTables();

  const unsaved = text !== (item?.content ?? "");
  const canChange = item && item.access !== "read";

  useEffect(() => {
    try {
      if (unsaved) sessionStorage.setItem(draftKey, JSON.stringify({ text, version }));
      else sessionStorage.removeItem(draftKey);
    } catch {
      // Too large for the browser to keep. The text is still in the editor.
    }
  }, [draftKey, text, unsaved, version]);

  // "Query this table" and "Use in a new query" arrive here with text.
  const incoming = !opened && (location.state as { text?: string } | null)?.text;
  useEffect(() => {
    if (!incoming) return;
    if (editor.current && !text.includes(incoming)) editor.current.append(incoming);
    navigate("/sql", { replace: true });
  }, [incoming]);

  async function run(agreed = 0, again?: string) {
    if (running) return;
    const id = newId();
    setRunning(id);
    setError("");
    setTab("results");
    try {
      const sql = again ?? editor.current!.toRun();
      asked.current = sql;
      const done = await api<Result>("/runs", "POST", { id, sql, item_id: item?.id, agreed });
      setResult(done);
      if (done.kind && !READS.has(done.kind) && done.status === "done") reload();
    } catch (e) {
      setResult(undefined);
      setError(messageOf(e));
    } finally {
      setRunning(undefined);
    }
  }

  async function save() {
    if (!canChange) return setDialog("save");
    if (!unsaved) return;
    setError("");
    try {
      const saved = await api<SavedItem>(`/items/${item.id}`, "PATCH", { version, content: text });
      setItem(saved);
      setVersion(saved.version);
    } catch (e) {
      setError(messageOf(e));
    }
  }

  async function star() {
    if (!item) return;
    const favorite = !item.favorite;
    try {
      await api(`/items/${item.id}/favorite`, "PUT", { favorite });
      setItem({ ...item, favorite });
    } catch (e) {
      setError(messageOf(e));
    }
  }

  return (
    <div className="sql wide">
      <aside aria-label="Tables">
        <h2>Tables</h2>
        <TableTree tree={tree} onOpen={loadColumns} onPick={(name) => editor.current?.insert(name)} />
        <ConnectedTableTree
          connected={connected}
          onOpen={loadConnectedColumns}
          onPick={(name) => editor.current?.insert(name)}
        />
      </aside>
      <div className="sql-main">
        {item && <ItemPath item={item} />}
        <div className="title-row">
          <div className="sql-name">
            <h1>{item?.name ?? "New query"}</h1>
            {item && (
              <button
                className="icon"
                aria-pressed={item.favorite}
                aria-label="Favorite"
                title={item.favorite ? "Remove from favorites" : "Add to favorites"}
                onClick={star}
              >
                <Star size={18} fill={item.favorite ? "currentColor" : "none"} />
              </button>
            )}
            {unsaved && text && <span className="muted">Not saved</span>}
            {item && item.access !== "manage" && <span className="muted">By {item.owner}</span>}
          </div>
          <div className="buttons">
            {item && (
              <button className="icon" title="New query" aria-label="New query" onClick={() => navigate("/sql")}>
                <Plus size={18} />
              </button>
            )}
            {item && (
              <button className="icon" title="Save a copy" aria-label="Save a copy" onClick={() => setDialog("save")}>
                <CopyPlus size={18} />
              </button>
            )}
            {item && (
              <VersionsButton
                item={item}
                content={text}
                canChange={!!canChange}
                onRestored={() => {
                  // The text that is not saved goes, because this one takes its place.
                  sessionStorage.removeItem(draftKey);
                  onRestored?.();
                }}
              />
            )}
            {item?.access === "manage" && user.role !== "viewer" && (
              <button onClick={() => setDialog("share")}>
                <UserRoundPlus size={18} /> Share
              </button>
            )}
            {(!item || canChange) && (
              <button onClick={save} disabled={!unsaved}>
                <Save size={18} /> Save
              </button>
            )}
            {running ? (
              <button className="primary" onClick={() => api(`/runs/${running}/stop`, "POST").catch(() => {})}>
                <Square size={16} fill="currentColor" /> Stop
              </button>
            ) : (
              <button className="primary" onClick={() => run()} title="Ctrl or ⌘ + Enter">
                <Play size={16} fill="currentColor" /> Run
              </button>
            )}
          </div>
        </div>
        <CodeEditor
          ref={editor}
          autoFocus
          initial={text}
          tables={tables}
          onChange={setText}
          onRun={() => run()}
          onSave={save}
        />
        <ErrorText>{error}</ErrorText>
        <div className="switch">
          <button aria-pressed={tab === "results"} onClick={() => setTab("results")}>
            Results
          </button>
          <button aria-pressed={tab === "history"} onClick={() => setTab("history")}>
            History
          </button>
        </div>
        {tab === "history" ? (
          <History item={item} onPick={(sql) => editor.current?.replaceAll(sql)} />
        ) : running ? (
          <Clock />
        ) : result ? (
          <ResultView
            result={result}
            name={item?.name ?? "query"}
            onAgree={(questions) => run(questions, asked.current)}
            onAskShifu={() => {
              beside.show(true);
              setRequest("Fix this error");
            }}
          />
        ) : (
          <p className="muted">Results appear here. To run only a part, select it first.</p>
        )}
      </div>

      {beside.open && (
        <ShifuPanel
          path={item ? `/sql/${item.id}` : "/sql"}
          code={() => ({ language: "sql", source: text, error: (!running && result?.error) || "" })}
          request={request}
          onRequestSent={() => setRequest(undefined)}
          onUseCode={(sql) => editor.current?.replaceAll(sql)}
          onClose={() => {
            beside.show(false);
            setRequest(undefined);
          }}
        />
      )}
      {dialog === "save" && (
        <SaveDialog
          name={item && `${item.name} (copy)`}
          content={text}
          onDone={(saved) => {
            setDialog(undefined);
            if (!saved) return;
            sessionStorage.removeItem(draftKey);
            navigate(`/sql/${saved.id}`);
          }}
        />
      )}
      {dialog === "share" && item && (
        <AccessDialog
          name={item.name}
          path={`/items/${item.id}/access`}
          note={() =>
            "Sharing gives people the query, not the data. They see results only if they have access to its tables."
          }
          onDone={() => setDialog(undefined)}
        />
      )}
    </div>
  );
}

export function SaveDialog({
  kind = "query",
  name,
  content,
  onDone,
}: {
  kind?: Item["kind"];
  name?: string;
  content: string;
  onDone: (saved?: SavedItem) => void;
}) {
  const folders = useData<Folder[]>("/folders");
  return (
    <Dialog title={name ? "Save a copy" : "Save query"} onClose={() => onDone()}>
      <Form
        submit="Save"
        onCancel={() => onDone()}
        action={async (values) =>
          onDone(
            await api<SavedItem>("/items", "POST", {
              kind,
              name: values.name,
              content,
              folder_id: values.folder ? Number(values.folder) : null,
            }),
          )
        }
      >
        <Field label="Name" name="name" defaultValue={name} maxLength={200} autoComplete="off" autoFocus required />
        <FolderField folders={folders.data ?? []} />
      </Form>
    </Dialog>
  );
}

// Results and history

function Clock() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSeconds((n) => n + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  return (
    <p className="muted" role="status">
      Running… {seconds > 0 && `${seconds} s`}
    </p>
  );
}

function ResultView({
  result,
  name,
  onAgree,
  onAskShifu,
}: {
  result: Result;
  name: string;
  onAgree: (questions: number) => void;
  onAskShifu: () => void;
}) {
  if (result.needs_yes) return <Agree text={result.error ?? ""} questions={result.needs_yes} onAgree={onAgree} />;
  if (result.status === "stopped") return <p role="status">Stopped after {formatSeconds(result.seconds)}.</p>;
  if (result.status === "failed")
    return (
      <>
        <pre role="alert" className="card query-error error">
          {result.error}
        </pre>
        {result.note && <p className="muted">{result.note}</p>}
        <button className="ask-fix" onClick={onAskShifu}>
          <ShifuFace /> Ask Shifu to fix this
        </button>
      </>
    );
  return (
    <>
      <p role="status">
        {result.steps && stepsText(result.steps)}
        {summary(result)}, {formatSeconds(result.seconds)}
        {result.note && <span className="muted">. {result.note}</span>}
      </p>
      {!!result.left_out?.length && (
        <p className="muted">
          LakeDojo's tables don't have {result.left_out.join(", ")}, so that part was left out. The rest was done.
        </p>
      )}
      {result.ran_as && (
        <details>
          <summary className="muted">Ran in the SQL of LakeDojo's engine</summary>
          <div className="code-block">
            <pre>{result.ran_as}</pre>
          </div>
        </details>
      )}
      <ResultRows result={result} name={name} count="" />
    </>
  );
}

const STATUS = { running: "Running", done: "Done", failed: "Failed", stopped: "Stopped" };

function History({ item, onPick }: { item?: Item; onPick: (sql: string) => void }) {
  const [mine, setMine] = useState(!item);
  const { data: runs, error } = useData<Run[]>(mine || !item ? "/runs" : `/items/${item.id}/runs`);
  return (
    <>
      {item && (
        <div className="history-choice">
          <label className="choice">
            <input type="radio" name="history" checked={!mine} onChange={() => setMine(false)} /> This query, by
            everyone
          </label>
          <label className="choice">
            <input type="radio" name="history" checked={mine} onChange={() => setMine(true)} /> Everything I ran
          </label>
        </div>
      )}
      <ErrorText>{error}</ErrorText>
      {runs?.length === 0 && <p className="muted">Nothing has been run yet.</p>}
      {runs && runs.length > 0 && (
        <div className="card table data">
          <table>
            <thead>
              <tr>
                <th>Started</th>
                {!mine && <th>Person</th>}
                <th>Result</th>
                <th className="number">Time</th>
                <th>Query</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => (
                <tr key={run.id}>
                  <td>{new Date(run.started_at).toLocaleString()}</td>
                  {!mine && <td>{run.person}</td>}
                  <td title={run.error ?? undefined} className={run.status === "failed" ? "error" : undefined}>
                    {run.status === "done" && run.row_count !== null ? formatRows(run.row_count) : STATUS[run.status]}
                  </td>
                  <td className="number">{run.seconds === null ? "" : formatSeconds(run.seconds)}</td>
                  <td>
                    <button className="link query-text" title="Put this in the editor" onClick={() => onPick(run.sql)}>
                      {run.sql.replace(/\s+/g, " ").slice(0, 200)}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
