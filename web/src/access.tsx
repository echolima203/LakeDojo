import { Copy, X } from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { api, linkHere, messageOf } from "./api";
import { type Level, useData } from "./data";
import { copyFrom, Dialog, Form } from "./ui";

export type Person = { id: number; name: string; email: string; role: string };

/** Someone who had access and then left the workspace has no role in it. */
const GONE = "not in this workspace";
type Access = {
  everyone: Level | null;
  owner: string;
  people: { user_id: number; name: string; role: string | null; level: Level }[];
};

/** Shares a schema, a query or a connection with everyone or with chosen people. */
export function AccessDialog({
  name,
  path,
  note,
  readOnly = false,
  link,
  extra,
  alsoSave,
  onDone,
}: {
  name: string;
  path: string;
  note: (owner: string) => string;
  /** For things that nobody can be allowed to change. */
  readOnly?: boolean;
  /** The address to give to these people. */
  link?: string;
  /** More to choose, under the people. */
  extra?: ReactNode;
  alsoSave?: () => Promise<void>;
  onDone: (saved: boolean) => void;
}) {
  const people = useData<Person[]>("/people");
  const [access, setAccess] = useState<Access>();
  const [error, setError] = useState("");
  useEffect(() => {
    api<Access>(path).then(setAccess, (e) => setError(messageOf(e)));
  }, [path]);

  const problem = error || people.error;
  if (problem || !access || !people.data)
    return (
      <Dialog title={`Who can use ${name}`} onClose={() => onDone(false)}>
        {problem && (
          <p role="alert" className="error">
            {problem}
          </p>
        )}
        <div className="actions">
          <button onClick={() => onDone(false)}>Close</button>
        </div>
      </Dialog>
    );

  const change = (part: Partial<Access>) => setAccess({ ...access, ...part });
  const others = people.data.filter((person) => !access.people.some((p) => p.user_id === person.id));

  return (
    <Dialog title={`Who can use ${name}`} onClose={() => onDone(false)}>
      <Form
        submit="Save"
        onCancel={() => onDone(false)}
        action={async () => {
          await api(path, "PUT", {
            everyone: access.everyone,
            people: access.people.map(({ user_id, level }) => ({ user_id, level })),
          });
          await alsoSave?.();
          onDone(true);
        }}
      >
        <p className="muted">{note(access.owner)}</p>
        <label className="person">
          <span className="grow">Everyone</span>
          <select
            value={access.everyone ?? ""}
            onChange={(e) => change({ everyone: (e.target.value || null) as Level | null })}
          >
            <option value="">No access</option>
            <option value="read">{readOnly ? "Can use" : "Can read"}</option>
            {!readOnly && <option value="write">Can change</option>}
          </select>
        </label>
        {access.people.map((person) => (
          <div key={person.user_id} className="person">
            <span className="grow">
              {person.name} <span className="tag">{person.role ?? GONE}</span>
            </span>
            <select
              aria-label={`Access for ${person.name}`}
              value={person.role === "viewer" ? "read" : person.level}
              disabled={person.role === "viewer"}
              onChange={(e) =>
                change({
                  people: access.people.map((p) =>
                    p.user_id === person.user_id ? { ...p, level: e.target.value as Level } : p,
                  ),
                })
              }
            >
              <option value="read">{readOnly ? "Can use" : "Can read"}</option>
              {!readOnly && <option value="write">Can change</option>}
            </select>
            <button
              type="button"
              className="icon"
              aria-label={`Remove ${person.name}`}
              onClick={() => change({ people: access.people.filter((p) => p.user_id !== person.user_id) })}
            >
              <X size={18} />
            </button>
          </div>
        ))}
        {others.length > 0 && (
          <select
            aria-label="Add a person"
            value=""
            onChange={(e) => {
              const person = others.find((p) => p.id === Number(e.target.value));
              if (person) change({ people: [...access.people, { ...person, user_id: person.id, level: "read" }] });
            }}
          >
            <option value="">Add a person…</option>
            {others.map((person) => (
              <option key={person.id} value={person.id}>
                {person.name} ({person.email})
              </option>
            ))}
          </select>
        )}
        {extra}
        {link && <CopyLink link={linkHere(link)} />}
      </Form>
    </Dialog>
  );
}

function CopyLink({ link }: { link: string }) {
  const input = useRef<HTMLInputElement>(null);
  const [copied, setCopied] = useState(false);
  const onlyHere = ["localhost", "127.0.0.1", "[::1]"].includes(new URL(link).hostname);
  return (
    <div className="copy-link">
      <label className="field">
        Link
        <input ref={input} readOnly value={link} onFocus={(event) => event.target.select()} />
      </label>
      <button type="button" onClick={async () => setCopied(await copyFrom(input.current!))}>
        <Copy size={16} /> {copied ? "Copied" : "Copy link"}
      </button>
      <small className="muted" role="status">
        {onlyHere
          ? "This link works only on this computer, because LakeDojo is open at “localhost”."
          : "People sign in to LakeDojo before they see it."}
      </small>
    </div>
  );
}
