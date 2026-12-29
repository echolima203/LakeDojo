import { Check } from "lucide-react";
import { lazy, Suspense, useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, messageOf } from "./api";
import { type AppActions, languageOf, type ProposedApp } from "./app-files";
import type { SavedItem } from "./data";
import { ErrorText } from "./ui";

const CodeDiff = lazy(() => import("./code-editor").then((editor) => ({ default: editor.CodeDiff })));

/** The files of an app that Shifu proposed. Nothing changes until the person accepts them. */
export function AppCard({
  proposal,
  actions,
  isLast,
  ready,
}: {
  proposal: ProposedApp;
  actions?: AppActions;
  /** It belongs to the last answer. Older ones make way. */
  isLast: boolean;
  /** The answer it belongs to is complete. */
  ready: boolean;
}) {
  if (proposal.name) return <NewApp proposal={proposal} ready={ready} />;
  return <Change proposal={proposal} actions={actions} isLast={isLast} />;
}

function Files({ proposal, now }: { proposal: ProposedApp; now?: Map<string, string> }) {
  return (
    <Suspense>
      {proposal.files.map(({ name, text }) => (
        <details key={name} open={!!now || undefined}>
          <summary>
            {name} {now && !now.has(name) && <span className="tag">new</span>}
          </summary>
          <CodeDiff before={now?.get(name)} after={text} language={languageOf(name)} />
        </details>
      ))}
    </Suspense>
  );
}

const names = ({ files }: ProposedApp) => files.map((file) => file.name).join(", ");

function Change({ proposal, actions, isLast }: { proposal: ProposedApp; actions?: AppActions; isLast: boolean }) {
  const [decided, setDecided] = useState<"rejected" | "again">();
  const title = `Change to ${names(proposal)}`;
  const now = new Map(actions?.files.map((file) => [file.name, file.text]));
  const accepted = !!actions && proposal.files.every((file) => now.get(file.name) === file.text);
  const undo = accepted ? actions.undo(proposal) : undefined;
  const isOpen = decided === "again" || (isLast && decided !== "rejected");
  return (
    <section className="card query app-files" aria-label={title}>
      <h3>{title}</h3>
      {!actions ? (
        <>
          <Files proposal={proposal} />
          <p className="muted">Open this chat beside the app to use it.</p>
        </>
      ) : accepted ? (
        <div className="buttons">
          <span className="muted done" role="status">
            <Check size={16} /> Accepted
          </span>
          {undo && <button onClick={undo}>Undo</button>}
        </div>
      ) : isOpen ? (
        <>
          <Files proposal={proposal} now={now} />
          <div className="buttons">
            <button className="primary" onClick={() => actions.accept(proposal)}>
              Accept
            </button>
            <button onClick={() => setDecided("rejected")}>Reject</button>
          </div>
        </>
      ) : (
        <div className="buttons">
          <span className="muted">Not used</span>
          <button onClick={() => setDecided("again")}>Look at it again</button>
        </div>
      )}
    </section>
  );
}

function NewApp({ proposal, ready }: { proposal: ProposedApp; ready: boolean }) {
  const key = `shifu-app-${proposal.id}`;
  const [made] = useState(() => localStorage.getItem(key));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const navigate = useNavigate();

  async function make() {
    setBusy(true);
    setError("");
    try {
      const { id } = await api<SavedItem>("/items", "POST", {
        kind: "app",
        name: proposal.name,
        content: JSON.stringify({ files: proposal.files }),
      });
      localStorage.setItem(key, String(id));
      navigate(`/apps/${id}/edit`);
    } catch (e) {
      setError(messageOf(e));
      setBusy(false);
    }
  }

  return (
    <section className="card query app-files" aria-label={`New app ${proposal.name}`}>
      <h3>New app: {proposal.name}</h3>
      <Files proposal={proposal} />
      <ErrorText>{error}</ErrorText>
      <div className="buttons">
        {made ? (
          <Link className="button" to={`/apps/${made}/edit`}>
            Go to the app
          </Link>
        ) : (
          <>
            <button className="primary" disabled={busy || !ready} onClick={make}>
              Make this app
            </button>
            <small className="muted">You can look at it and change it before you deploy it.</small>
          </>
        )}
      </div>
    </section>
  );
}
