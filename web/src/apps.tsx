import { AppWindow, ExternalLink, Globe, Pencil, Plus, RefreshCw, UserRoundPlus } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router";
import { AccessDialog } from "./access";
import { api, messageOf, type User } from "./api";
import { type Deployed, writtenAt } from "./app-files";
import { type Folder, type Item, type SavedItem, useData } from "./data";
import { ItemIcon } from "./item-icon";
import { Dialog, ErrorText, Field, Form } from "./ui";
import { FolderField } from "./workspace";

const TEMPLATES = {
  streamlit: {
    name: "Streamlit",
    about: "Only Python. Good for charts, filters and forms.",
  },
  page: {
    name: "Own page",
    about: "Your own HTML, with a small Python program behind it.",
  },
};

export function AppsPage() {
  const { data: items, error } = useData<Item[]>("/items");
  const online = useData<Deployed[]>("/apps");
  const [creating, setCreating] = useState(false);
  const [trying, setTrying] = useState("");
  const [problem, setProblem] = useState("");
  const navigate = useNavigate();
  const apps = (items ?? [])
    .filter((item) => item.kind === "app")
    .sort((a, b) => (b.opened_at ?? "").localeCompare(a.opened_at ?? ""));
  const isOnline = new Map(online.data?.map((one) => [one.item_id, one]));

  async function tryExample() {
    setProblem("");
    setTrying("Getting the data…");
    try {
      const { id, version } = await api<SavedItem>("/apps/new", "POST", { name: "CO₂ by country", template: "co2" });
      setTrying("Starting the app…");
      try {
        await api(`/apps/${id}/deploy`, "POST", { version });
      } catch (e) {
        // The app is there, so its own page is the place to see what is wrong.
        navigate(`/apps/${id}/edit`, { state: { error: messageOf(e) } });
        return;
      }
      navigate(`/apps/${id}`);
    } catch (e) {
      setProblem(messageOf(e));
      setTrying("");
    }
  }

  const buttons = (
    <div className="buttons">
      <button onClick={tryExample} disabled={!!trying}>
        <Globe size={18} /> {trying || "Try the CO₂ example"}
      </button>
      <button className="primary" onClick={() => setCreating(true)}>
        <Plus size={18} /> New app
      </button>
    </div>
  );
  return (
    <>
      {items && apps.length === 0 ? (
        <section className="empty">
          <AppWindow size={36} />
          <h1>Apps</h1>
          <p>
            Make a page that shows your tables, asks people something or calculates it. Everyone you share it with opens
            it here with a link.
          </p>
          {buttons}
          <ErrorText>{problem}</ErrorText>
        </section>
      ) : (
        <>
          <div className="title-row">
            <h1>Apps</h1>
            {buttons}
          </div>
          <ErrorText>{problem || error || online.error}</ErrorText>
          {apps.length > 0 && online.data && (
            <ul className="card list">
              {apps.map((item) => (
                <li key={item.id}>
                  <ItemIcon kind="app" />
                  <span className="grow">
                    <Link to={`/apps/${item.id}`}>{item.name}</Link>
                    <small className="muted">
                      {item.access === "manage" ? (item.shared ? "Shared · " : "") : `By ${item.owner} · `}
                      {isOnline.has(item.id)
                        ? `Deployed ${new Date(isOnline.get(item.id)!.deployed_at).toLocaleDateString()}`
                        : "Not deployed"}
                    </small>
                  </span>
                  {item.access !== "read" && isOnline.has(item.id) && (
                    <Link
                      className="button icon"
                      to={`/apps/${item.id}/edit`}
                      title="Edit"
                      aria-label={`Edit ${item.name}`}
                    >
                      <Pencil size={16} />
                    </Link>
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {creating && <NewApp onCancel={() => setCreating(false)} />}
    </>
  );
}

function NewApp({ onCancel }: { onCancel: () => void }) {
  const folders = useData<Folder[]>("/folders");
  const navigate = useNavigate();
  return (
    <Dialog title="New app" onClose={onCancel}>
      <Form
        submit="Create"
        onCancel={onCancel}
        action={async (values) => {
          const made = await api<SavedItem>("/apps/new", "POST", {
            name: values.name,
            template: values.template,
            folder_id: values.folder ? Number(values.folder) : null,
          });
          navigate(`/apps/${made.id}/edit`);
        }}
      >
        <Field label="Name" name="name" maxLength={200} autoComplete="off" autoFocus required />
        <fieldset>
          <legend>Start with</legend>
          {Object.entries(TEMPLATES).map(([id, { name, about }], i) => (
            <label key={id} className="choice">
              <input type="radio" name="template" value={id} defaultChecked={i === 0} />
              <span>
                <b>{name}</b> <small className="muted">{about}</small>
              </span>
            </label>
          ))}
        </fieldset>
        <FolderField folders={folders.data ?? []} />
      </Form>
    </Dialog>
  );
}

export const sharingNote = (deployed: Deployed | null | undefined) => () =>
  `People who can read it open the app, and can see its code. The app reads tables with the rights of ${
    deployed ? `${deployed.deployed_by}, who deployed it` : "whoever deploys it"
  }. So people see everything that it shows, also when they have no access to those tables.`;

/** The address of only the app, without the menu of LakeDojo. This is the link to share. */
export const fullPage = (id: number) => `/apps/${id}/full`;

/** An app as people use it, inside LakeDojo or as a full page. */
export default function AppPage({ user, full = false }: { user: User; full?: boolean }) {
  const { id } = useParams();
  const item = useData<SavedItem>(`/items/${id}`);
  const about = useData<{ deployed: Deployed | null }>(`/apps/${id}`);
  const name = item.data?.name;
  useEffect(() => {
    if (!full || !name) return;
    const before = document.title;
    document.title = name;
    return () => {
      document.title = before;
    };
  }, [full, name]);
  if (!item.data || !about.data)
    return (
      <>
        <ErrorText>{item.error ?? about.error}</ErrorText>
        {item.error && (
          <p className="note">
            <Link to="/apps">Go to your apps</Link>
          </p>
        )}
      </>
    );
  const { deployed } = about.data;
  if (deployed && full)
    return (
      <main className="app-full">
        <AppFrame item={item.data} />
      </main>
    );
  if (deployed) return <OpenApp key={id} item={item.data} deployed={deployed} user={user} />;
  if (item.data.access !== "read") return <Navigate to={`/apps/${id}/edit`} replace />;
  return (
    <section className="empty">
      <AppWindow size={36} />
      <h1>{item.data.name}</h1>
      <p>This app is not online now. Ask {item.data.owner} to deploy it.</p>
    </section>
  );
}

/** The page of the app itself. Another "turn" opens it again. */
function AppFrame({ item, turn = 0 }: { item: SavedItem; turn?: number }) {
  const [address, setAddress] = useState<string>();
  const [error, setError] = useState("");
  const [blocked, setBlocked] = useState(false);

  /** The page can't be read from here, but the server knows what it asked for. */
  function check() {
    const ticket = address?.split("/")[2] ?? "";
    setTimeout(() => {
      api<{ blocked: boolean }>(`/apps/${item.id}/blocked?${new URLSearchParams({ ticket })}`).then(
        (found) => setBlocked(found.blocked),
        () => undefined,
      );
    }, 3000);
  }

  useEffect(() => {
    let current = true;
    setAddress(undefined);
    setBlocked(false);
    setError("");
    api<{ address: string }>(`/apps/${item.id}/open`, "POST").then(
      (opened) => current && setAddress(opened.address),
      (e) => current && setError(messageOf(e)),
    );
    return () => {
      current = false;
    };
  }, [item.id, turn]);

  return (
    <>
      {blocked && (
        <p className="error" role="alert">
          This browser blocks the scripts of the app, so its page stays empty. Open LakeDojo in Chrome, Edge or Firefox.
        </p>
      )}
      {error ? (
        <pre className="error app-error" role="alert">
          {error}
        </pre>
      ) : address ? (
        // Without allow-same-origin the app is another site for the browser, so it can't act in LakeDojo.
        <iframe
          title={item.name}
          src={address}
          onLoad={check}
          sandbox="allow-scripts allow-forms allow-modals allow-downloads allow-popups allow-popups-to-escape-sandbox"
        />
      ) : (
        <p className="muted" role="status">
          Starting the app…
        </p>
      )}
    </>
  );
}

function OpenApp({ item, deployed, user }: { item: SavedItem; deployed: Deployed; user: User }) {
  const [sharing, setSharing] = useState(false);
  const [turn, setTurn] = useState(0);

  return (
    <div className="wide app-view">
      <div className="title-row">
        <div className="sql-name">
          <h1>{item.name}</h1>
          {item.access !== "manage" && <span className="muted">By {item.owner}</span>}
        </div>
        <div className="buttons">
          <button
            className="icon"
            title={`Start again from the first page. Deployed ${writtenAt(deployed.deployed_at)}`}
            aria-label="Reload the app"
            onClick={() => setTurn(turn + 1)}
          >
            <RefreshCw size={18} />
          </button>
          <a
            className="button icon"
            href={fullPage(item.id)}
            target="_blank"
            rel="noreferrer"
            title="Open in a new tab"
            aria-label="Open the app in a new tab"
          >
            <ExternalLink size={18} />
          </a>
          {item.access === "manage" && user.role !== "viewer" && (
            <button onClick={() => setSharing(true)}>
              <UserRoundPlus size={18} /> Share
            </button>
          )}
          {item.access !== "read" && (
            <Link className="button" to={`/apps/${item.id}/edit`}>
              <Pencil size={18} /> Edit
            </Link>
          )}
        </div>
      </div>
      <AppFrame item={item} turn={turn} />
      {sharing && (
        <AccessDialog
          name={item.name}
          path={`/items/${item.id}/access`}
          note={sharingNote(deployed)}
          link={location.origin + fullPage(item.id)}
          onDone={() => setSharing(false)}
        />
      )}
    </div>
  );
}
