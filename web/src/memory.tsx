import { Brain, Check, Pencil, Plus, Trash2, TriangleAlert, X } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router";
import { api, messageOf, type User } from "./api";
import { useData } from "./data";
import { moment } from "./jobs";
import { DeleteDialog, Dialog, ErrorText, Form } from "./ui";

const MAX_LENGTH = 300;
export const MEMORY_PAGE = "/shifu/skills#memory";

type Memory = { id: number; text: string; for_everyone: boolean; updated_by: string | null; updated_at: string };

/** Something that Shifu proposed to remember, change or forget. It does nothing until the person clicks. */
export type ProposedMemory = {
  type: "memory";
  id: string;
  /** Empty to forget what it replaces. */
  text: string;
  replaces: { id: number; text: string; for_everyone: boolean } | null;
  may_share: boolean;
  /** Shifu saw more for this answer than what the person typed. */
  read_more: boolean;
  state: "open" | "saved" | "deleted" | "refused";
  /** The text that the person saved. */
  saved?: string;
  for_everyone?: boolean;
};

const DONE = { saved: "Shifu remembers this", deleted: "Shifu forgot this", refused: "Not remembered" };

export function MemoryCard({
  proposal,
  question,
  ready,
}: {
  proposal: ProposedMemory;
  question: number;
  /** The answer it belongs to is complete. */
  ready: boolean;
}) {
  const [now, setNow] = useState(proposal);
  const [text, setText] = useState(proposal.text);
  const [shared, setShared] = useState(proposal.replaces?.for_everyone ?? false);
  const [values, setValues] = useState<string[]>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const forget = !proposal.text;

  async function send(what: "accept" | "forget" | "refuse") {
    setBusy(true);
    setError("");
    try {
      const reply = await api<ProposedMemory | { values: string[] }>(
        `/shifu/questions/${question}/memories/${proposal.id}/${what}`,
        "POST",
        what === "accept" ? { text, for_everyone: shared, shown_values: values !== undefined } : undefined,
      );
      if ("values" in reply) setValues(reply.values);
      else setNow(reply);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }

  function save(event: FormEvent) {
    event.preventDefault();
    send(forget ? "forget" : "accept");
  }

  if (now.state !== "open") {
    return (
      <section className="card query memory" aria-label="Memory">
        <p>{now.saved ?? (now.text || now.replaces?.text)}</p>
        <div className="done" role="status">
          {now.state === "refused" ? <X size={16} /> : <Check size={16} />}
          <span>
            {forget && now.state === "refused" ? "Shifu still remembers this" : DONE[now.state]}
            {now.state === "saved" && (now.for_everyone ? ", for everyone here." : ", for your own chats.")}
          </span>
          {now.state === "saved" && <Link to={MEMORY_PAGE}>See all</Link>}
        </div>
      </section>
    );
  }
  const id = `memory-${proposal.id}`;
  return (
    <form className="card query memory" aria-label="Memory" onSubmit={save}>
      <h3 className="with-icon">
        <Brain size={18} />
        <label htmlFor={forget ? undefined : id}>
          {forget ? "Forget this?" : proposal.replaces ? "Change what Shifu remembers?" : "Should Shifu remember this?"}
        </label>
      </h3>
      {proposal.replaces && <p className={forget ? undefined : "muted"}>{forget ? "" : "Now: "}{proposal.replaces.text}</p>}
      {!forget && (
        <textarea
          id={id}
          className="long"
          rows={2}
          maxLength={MAX_LENGTH}
          required
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setValues(undefined);
          }}
        />
      )}
      {forget && proposal.replaces?.for_everyone && <p>Shifu then forgets it for everyone here.</p>}
      {!forget && proposal.may_share && (
        <label className="choice">
          <input
            type="checkbox"
            checked={shared}
            onChange={(e) => {
              setShared(e.target.checked);
              setValues(undefined);
            }}
          />
          <span>
            For everyone here
            <small className="muted">Everyone can read it, also people who can't open the same tables.</small>
          </span>
        </label>
      )}
      {values && (
        <div className="warning" role="alert">
          <TriangleAlert size={18} />
          <p>
            <strong>This has values from a table: {values.join(", ")}.</strong> Everyone here could read them. Take them out,
            or save it like this.
          </p>
        </div>
      )}
      {!forget && proposal.read_more && (
        <small className="muted">
          For this answer Shifu also looked at more than your question, such as tables, a file or a page. Check that this is
          what you want.
        </small>
      )}
      <ErrorText>{error}</ErrorText>
      <div className="buttons">
        <button className="primary" disabled={busy || !ready}>
          {forget ? "Forget" : values ? "Save for everyone anyway" : "Remember"}
        </button>
        <button type="button" disabled={busy || !ready} onClick={() => send("refuse")}>
          {forget ? "Keep it" : "Don't remember"}
        </button>
      </div>
    </form>
  );
}

/** Everything that Shifu remembers for this person, on the page with the instructions and skills. */
export function Memories({ user }: { user: User }) {
  const { data, error, reload } = useData<Memory[]>("/shifu/memories");
  const [dialog, setDialog] = useState<{ edit?: Memory } | { delete: Memory } | "all">();
  const place = useRef<HTMLElement>(null);
  const { hash } = useLocation();
  const loaded = data !== undefined;
  useEffect(() => {
    if (loaded && hash === "#memory") place.current?.scrollIntoView();
  }, [loaded, hash]);
  const isAdmin = user.role === "admin";
  const close = (changed: boolean) => {
    setDialog(undefined);
    if (changed) reload();
  };
  const groups = [
    { title: "Only for you", memories: data?.filter((memory) => !memory.for_everyone) ?? [] },
    { title: "For everyone", memories: data?.filter((memory) => memory.for_everyone) ?? [] },
  ];
  return (
    <section ref={place} aria-labelledby="memory-title">
      <div className="title-row section">
        <h2 id="memory-title">Memory</h2>
        <div className="buttons">
          {groups[0].memories.length > 1 && <button onClick={() => setDialog("all")}>Forget all of yours…</button>}
          <button onClick={() => setDialog({})}>
            <Plus size={18} /> New memory
          </button>
        </div>
      </div>
      <p className="muted">
        Shifu keeps these facts and wishes in mind in every chat. In a chat, say "Remember that…". Shifu saves nothing before
        you click. Only you can see your own.
      </p>
      <ErrorText>{error}</ErrorText>
      {data?.length === 0 && <p>Shifu doesn't remember anything yet.</p>}
      {groups.map(
        ({ title, memories }) =>
          memories.length > 0 && (
            <div key={title}>
              <h3 className="memory-group">{title}</h3>
              <ul className="card skills">
                {memories.map((memory) => (
                  <li key={memory.id}>
                    <div>
                      <p>{memory.text}</p>
                      <small className="muted">
                        {memory.for_everyone && memory.updated_by && `${memory.updated_by}, `}
                        {moment(memory.updated_at)}
                      </small>
                    </div>
                    {(isAdmin || !memory.for_everyone) && (
                      <>
                        <button
                          className="icon"
                          title="Edit"
                          aria-label={`Edit: ${memory.text}`}
                          onClick={() => setDialog({ edit: memory })}
                        >
                          <Pencil size={16} />
                        </button>
                        <button
                          className="icon"
                          title="Delete"
                          aria-label={`Delete: ${memory.text}`}
                          onClick={() => setDialog({ delete: memory })}
                        >
                          <Trash2 size={16} />
                        </button>
                      </>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ),
      )}
      {dialog === "all" ? (
        <DeleteDialog what="everything Shifu remembers about you" path="/shifu/memories" onDone={close} />
      ) : (
        dialog &&
        ("delete" in dialog ? (
          <DeleteDialog what={dialog.delete.text} path={`/shifu/memories/${dialog.delete.id}`} onDone={close} />
        ) : (
          <MemoryDialog memory={dialog.edit} isAdmin={isAdmin} onDone={close} />
        ))
      )}
    </section>
  );
}

function MemoryDialog({ memory, isAdmin, onDone }: { memory?: Memory; isAdmin: boolean; onDone: (changed: boolean) => void }) {
  return (
    <Dialog title={memory ? "Change memory" : "New memory"} onClose={() => onDone(false)}>
      <Form
        submit="Save"
        onCancel={() => onDone(false)}
        action={async (values) => {
          const body = { text: values.text, for_everyone: values.for_everyone === "on" };
          await (memory ? api(`/shifu/memories/${memory.id}`, "PUT", body) : api("/shifu/memories", "POST", body));
          onDone(true);
        }}
      >
        <div className="field">
          <label htmlFor="memory-text">What Shifu should remember</label>
          <textarea
            id="memory-text"
            name="text"
            className="long"
            rows={3}
            maxLength={MAX_LENGTH}
            defaultValue={memory?.text}
            placeholder="Our year starts in April."
            required
          />
          <small className="muted">One fact or wish. Don't put passwords in it.</small>
        </div>
        {isAdmin && (
          <label className="choice">
            <input type="checkbox" name="for_everyone" defaultChecked={memory?.for_everyone} />
            <span>
              For everyone here
              <small className="muted">
                Everyone can read it, so leave out values from tables that not everybody can open.
              </small>
            </span>
          </label>
        )}
      </Form>
    </Dialog>
  );
}
