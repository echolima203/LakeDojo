import { CopyPlus, Pencil, Plus, Rocket, Star, Trash2, UserRoundPlus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";
import { AccessDialog } from "./access";
import { AllowSites } from "./allow-sites";
import { api, messageOf, type User } from "./api";
import { type AppActions, type AppFile, type Deployed, languageOf, type ProposedApp, writtenAt } from "./app-files";
import { fullPage, sharingNote } from "./apps";
import { SAVE_TEXT, useAutosave } from "./autosave";
import { useBeside } from "./beside";
import { CodeEditor, type Editor } from "./code-editor";
import { type SavedItem, useData } from "./data";
import { AppShifu } from "./shifu";
import { SaveDialog } from "./sql";
import { Dialog, ErrorText, Field, Form, ShifuFace } from "./ui";
import { VersionsButton } from "./versions";
import { ItemPath } from "./workspace";

/** What an admin allows all apps that have internet access. */
type Web = "all" | "listed" | "none";
const WEB: Record<Web, string> = {
  all: "The app can use every public site.",
  listed: "The app can use the sites that an admin allows.",
  none: "An admin has turned this off for all apps, so the switch does nothing now.",
};

const FIRST = ["app.py", "index.html"];

export default function EditAppPage({ user }: { user: User }) {
  const { id } = useParams();
  const item = useData<SavedItem>(`/items/${id}`);
  const about = useData<{ deployed: Deployed | null; web: Web }>(`/apps/${id}`);
  if (item.data && about.data) return (
      <EditApp
        key={`${id} ${item.data.version}`}
        opened={item.data}
        before={about.data.deployed}
        web={about.data.web}
        user={user}
        onRestored={item.reload}
      />
    );
  return <ErrorText>{item.error ?? about.error}</ErrorText>;
}

type Open =
  { what: "share" | "copy" | "add" | "offline" } | { what: "rename"; file: string } | { what: "delete"; file: string };

function EditApp({
  opened,
  before,
  web,
  user,
  onRestored,
}: {
  opened: SavedItem;
  before: Deployed | null;
  web: Web;
  user: User;
  onRestored: () => void;
}) {
  const [item, setItem] = useState(opened);
  const [saved] = useState(() => JSON.parse(opened.content) as { files: AppFile[]; internet?: boolean });
  const [files, setFiles] = useState<AppFile[]>(saved.files);
  const [internet, setInternet] = useState(!!saved.internet);
  const [current, setCurrent] = useState(
    () => FIRST.find((name) => files.some((file) => file.name === name)) ?? files[0]?.name,
  );
  const [deployed, setDeployed] = useState(before);
  const [error, setError] = useState("");
  const location = useLocation();
  const [failed, setFailed] = useState((location.state as { error?: string } | null)?.error ?? "");
  const [blocked, setBlocked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState<Open>();
  const [request, setRequest] = useState<string>();
  const beside = useBeside();
  const editor = useRef<Editor>(null);
  const navigate = useNavigate();

  const canChange = item.access !== "read";
  const content = JSON.stringify(internet ? { files, internet } : { files });
  const { saveState, save, version, isSaved } = useAutosave(opened, content, canChange, setError);
  const file = files.find((one) => one.name === current) ?? files[0];

  // Whether people use these files or older ones is for the server to say.
  const firstTime = useRef(true);
  useEffect(() => {
    if (firstTime.current) firstTime.current = false;
    else if (saveState === "saved")
      api<{ deployed: Deployed | null }>(`/apps/${item.id}`).then(
        (now) => setDeployed(now.deployed),
        () => {},
      );
  }, [saveState]);

  const change = (name: string, text: string) =>
    setFiles((all) => all.map((one) => (one.name === name ? { name, text } : one)));

  async function deploy() {
    setBusy(true);
    setFailed("");
    setBlocked([]);
    try {
      await save();
      if (!isSaved()) return;
      const now = await api<{ deployed: Deployed }>(`/apps/${item.id}/deploy`, "POST", { version: version.current });
      setDeployed(now.deployed);
    } catch (e) {
      setFailed(messageOf(e));
      // It may have stopped because it could not call a site while it started.
      api<AppLog>(`/apps/${item.id}/log`).then(
        (log) => setBlocked(log.blocked),
        () => {},
      );
    } finally {
      setBusy(false);
    }
  }

  async function star() {
    const favorite = !item.favorite;
    try {
      await api(`/items/${item.id}/favorite`, "PUT", { favorite });
      setItem({ ...item, favorite });
    } catch (e) {
      setError(messageOf(e));
    }
  }

  /** Puts these files in the app, and opens the first of them. */
  function put(changed: AppFile[]) {
    const names = new Set(files.map((one) => one.name));
    const texts = new Map(changed.map((one) => [one.name, one.text]));
    setFiles([
      ...files.map((one) => ({ ...one, text: texts.get(one.name) ?? one.text })),
      ...changed.filter((one) => !names.has(one.name)),
    ]);
    const shown = texts.has(file?.name) ? file.name : changed[0].name;
    if (shown === file?.name) editor.current?.replaceAll(texts.get(shown)!);
    setCurrent(shown);
  }

  const replaced = useRef(new Map<string, AppFile[]>()); // the files before a proposal was accepted
  const actions: AppActions = {
    files,
    accept: (proposal: ProposedApp) => {
      replaced.current.set(proposal.id, files);
      put(proposal.files);
    },
    undo: ({ id, files: made }) => {
      const old = replaced.current.get(id);
      if (!old) return undefined;
      return () => {
        const added = new Set(made.filter(({ name }) => !old.some((one) => one.name === name)).map(({ name }) => name));
        const back = old.filter(({ name }) => made.some((one) => one.name === name));
        if (back.length) put(back);
        setFiles((all) => all.filter((one) => !added.has(one.name)));
      };
    },
  };

  /** The file that gets another name, or nothing for a new one. */
  const renaming = open?.what === "rename" ? open.file : open?.what === "add" ? "" : undefined;
  const names = files.map((one) => one.name);
  const checkName = (name: string) => {
    if (names.some((other) => other.toLowerCase() === name.toLowerCase()))
      throw new Error("There is already a file with this name.");
  };

  return (
    <div className="wide">
      <ItemPath item={item} />
      <div className="title-row">
        <div className="sql-name">
          <h1>{item.name}</h1>
          <button
            className="icon"
            aria-pressed={item.favorite}
            aria-label="Favorite"
            title={item.favorite ? "Remove from favorites" : "Add to favorites"}
            onClick={star}
          >
            <Star size={18} fill={item.favorite ? "currentColor" : "none"} />
          </button>
          <span className="muted" role="status">
            {canChange ? SAVE_TEXT[saveState] : `By ${item.owner}. Your changes are not saved.`}
          </span>
        </div>
        <div className="buttons">
          <button
            className="icon"
            title="Save a copy"
            aria-label="Save a copy"
            onClick={() => setOpen({ what: "copy" })}
          >
            <CopyPlus size={18} />
          </button>
          <VersionsButton
            item={item}
            content={content}
            canChange={canChange}
            before={save}
            onRestored={onRestored}
          />
          {item.access === "manage" && user.role !== "viewer" && (
            <button onClick={() => setOpen({ what: "share" })}>
              <UserRoundPlus size={18} /> Share
            </button>
          )}
          {deployed && (
            <Link className="button" to={`/apps/${item.id}`}>
              Open app
            </Link>
          )}
          {canChange && (
            <button className="primary" onClick={deploy} disabled={busy || files.length === 0}>
              <Rocket size={18} /> {busy ? "Deploying…" : "Deploy"}
            </button>
          )}
        </div>
      </div>
      <ErrorText>{error}</ErrorText>
      <p className="muted">
        {!deployed ? (
          "Not deployed yet. Deploy puts it online for you and the people you share it with."
        ) : (
          <>
            Deployed {writtenAt(deployed.deployed_at)} by {deployed.deployed_by}, with their access to tables.{" "}
            {!deployed.active &&
              "That account is closed, so the app can't read tables until someone deploys it again. "}
            {(deployed.changed || saveState !== "saved") && "Your last changes are not deployed yet. "}
            {canChange && (
              <button className="link" onClick={() => setOpen({ what: "offline" })}>
                Take offline
              </button>
            )}
          </>
        )}
      </p>
      {failed && (
        <section className="card app-failed" role="alert">
          <pre className="error app-error">{failed}</pre>
          {blocked.length > 0 && <AllowSites sites={blocked} kind="apps" />}
          <button
            onClick={() => {
              setRequest("The app could not be deployed. Fix the error");
              beside.show(true);
            }}
          >
            <ShifuFace /> Ask Shifu to fix this
          </button>
        </section>
      )}

      <label className="choice app-internet">
        <input
          type="checkbox"
          checked={internet}
          disabled={!canChange}
          onChange={(e) => setInternet(e.target.checked)}
        />
        <span>
          Internet access
          <small className="muted">
            {WEB[web]} {canChange && "A change counts after you deploy."}{" "}
            {user.role === "admin" && <Link to="/packages">Choose the sites for all apps</Link>}
          </small>
        </span>
      </label>

      <div className="title-row app-tabs">
        <div className="switch" role="group" aria-label="Files">
          {names.map((name) => (
            <button key={name} aria-pressed={name === file?.name} onClick={() => setCurrent(name)}>
              {name}
            </button>
          ))}
          {canChange && (
            <button
              className="icon"
              title="Add a file"
              aria-label="Add a file"
              onClick={() => setOpen({ what: "add" })}
            >
              <Plus size={16} />
            </button>
          )}
        </div>
        {canChange && file && (
          <div className="buttons">
            <button
              className="icon"
              title={`Rename ${file.name}`}
              aria-label={`Rename ${file.name}`}
              onClick={() => setOpen({ what: "rename", file: file.name })}
            >
              <Pencil size={16} />
            </button>
            <button
              className="icon"
              title={`Delete ${file.name}`}
              aria-label={`Delete ${file.name}`}
              onClick={() => setOpen({ what: "delete", file: file.name })}
            >
              <Trash2 size={16} />
            </button>
          </div>
        )}
      </div>
      {file ? (
        <div className="app-code">
          <CodeEditor
            key={file.name}
            ref={editor}
            initial={file.text}
            language={languageOf(file.name)}
            onChange={(text) => change(file.name, text)}
            onSave={save}
          />
        </div>
      ) : (
        <p className="muted">There are no files. An app starts with app.py or index.html.</p>
      )}
      {canChange && deployed && (
        <Log
          key={deployed.number}
          app={item.id}
          onAsk={(text) => {
            setFailed(text);
            setRequest("The app shows an error. Fix it");
            beside.show(true);
          }}
        />
      )}

      {beside.open && (
        <AppShifu
          chatKey={`shifu-chat-${user.id}-${item.id}`}
          place={{ path: `/apps/${item.id}/edit`, name: item.name }}
          app={() => ({ files, internet, open: file?.name, error: failed.slice(-5_000) })}
          actions={actions}
          request={request}
          onRequestSent={() => setRequest(undefined)}
          onClose={() => {
            beside.show(false);
            setRequest(undefined);
          }}
        />
      )}
      {renaming !== undefined && (
        <Dialog title={renaming ? `Rename ${renaming}` : "New file"} onClose={() => setOpen(undefined)}>
          <Form
            submit={renaming ? "Rename" : "Add"}
            onCancel={() => setOpen(undefined)}
            action={async ({ name }) => {
              if (name.toLowerCase() !== renaming.toLowerCase()) checkName(name);
              setFiles(
                renaming
                  ? files.map((one) => (one.name === renaming ? { ...one, name } : one))
                  : [...files, { name, text: "" }],
              );
              setCurrent(name);
              setOpen(undefined);
            }}
          >
            <Field
              label="Name"
              name="name"
              defaultValue={renaming}
              pattern="[A-Za-z0-9_][A-Za-z0-9_.\-]{0,99}"
              title="Letters, digits, _, - and ."
              hint="Such as page.js, style.css, helpers.py, or requirements.txt for packages from PyPI."
              autoComplete="off"
              autoFocus
              required
            />
          </Form>
        </Dialog>
      )}
      {open?.what === "delete" && (
        <Dialog title={`Delete ${open.file}?`} onClose={() => setOpen(undefined)}>
          <Form
            submit="Delete"
            onCancel={() => setOpen(undefined)}
            action={async () => {
              setFiles(files.filter((one) => one.name !== open.file));
              setOpen(undefined);
            }}
          >
            <p>This can't be undone. The app that is online keeps it until you deploy again.</p>
          </Form>
        </Dialog>
      )}
      {open?.what === "offline" && (
        <Dialog title={`Take ${item.name} offline?`} onClose={() => setOpen(undefined)}>
          <Form
            submit="Take offline"
            onCancel={() => setOpen(undefined)}
            action={async () => {
              await api(`/apps/${item.id}/deployment`, "DELETE");
              setDeployed(null);
              setOpen(undefined);
            }}
          >
            <p>Nobody can open it until you deploy it again. Its files and what it has stored stay.</p>
          </Form>
        </Dialog>
      )}
      {open?.what === "share" && (
        <AccessDialog
          name={item.name}
          path={`/items/${item.id}/access`}
          note={sharingNote(deployed)}
          link={deployed ? window.location.origin + fullPage(item.id) : undefined}
          onDone={() => setOpen(undefined)}
        />
      )}
      {open?.what === "copy" && (
        <SaveDialog
          kind="app"
          name={`${item.name} (copy)`}
          content={content}
          onDone={(saved) => {
            setOpen(undefined);
            if (saved) navigate(`/apps/${saved.id}/edit`);
          }}
        />
      )}
    </div>
  );
}

type AppLog = { text: string; running: boolean; stored: number; most: number; blocked: string[] };

const TROUBLE = "Traceback (most recent call last)";

/** What the program printed, with its errors. */
function Log({ app, onAsk }: { app: number; onAsk: (error: string) => void }) {
  const [log, setLog] = useState<AppLog>();
  const [error, setError] = useState("");
  const [turn, setTurn] = useState(0);
  const [clearing, setClearing] = useState(false);
  useEffect(() => {
    if (!turn) return;
    api<AppLog>(`/apps/${app}/log`).then(
      (now) => {
        setLog(now);
        setError("");
      },
      (e) => setError(messageOf(e)),
    );
  }, [app, turn]);
  const at = log?.text.lastIndexOf(TROUBLE) ?? -1;
  return (
    <details className="app-log" onToggle={(e) => e.currentTarget.open && setTurn((n) => n + 1)}>
      <summary>Log</summary>
      <ErrorText>{error}</ErrorText>
      {log && (
        <>
          <pre className="card">{log.text || "The app has printed nothing yet."}</pre>
          {log.blocked.length > 0 && <AllowSites key={log.blocked.join()} sites={log.blocked} kind="apps" />}
          <p className={log.stored > log.most ? "error" : "muted"}>
            This app stores {megabytes(log.stored)} of the {megabytes(log.most)} that an app may use.
            {log.stored > log.most && " It is full and can't start until you clear what it stores."}
          </p>
          <div className="buttons">
            <button onClick={() => setTurn(turn + 1)}>Refresh</button>
            {log.stored >= 0.05 && <button onClick={() => setClearing(true)}>Clear what it stores</button>}
            {at >= 0 && (
              <button onClick={() => onAsk(log.text.slice(at))}>
                <ShifuFace /> Ask Shifu to fix the last error
              </button>
            )}
          </div>
        </>
      )}
      {clearing && (
        <Dialog title="Clear what this app stores?" onClose={() => setClearing(false)}>
          <Form
            submit="Clear"
            onCancel={() => setClearing(false)}
            action={async () => {
              await api(`/apps/${app}/stored`, "DELETE");
              setClearing(false);
              setTurn((n) => n + 1);
            }}
          >
            <p>
              Everything the app has saved itself is deleted, for everyone who uses it. This can't be undone.
              Its files and the tables in the Catalog stay. The app starts empty the next time someone opens it.
            </p>
          </Form>
        </Dialog>
      )}
    </details>
  );
}

function megabytes(size: number): string {
  return size < 10 ? `${size.toFixed(1)} MB` : `${Math.round(size).toLocaleString()} MB`;
}
