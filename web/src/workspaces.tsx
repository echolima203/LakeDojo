import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, messageOf, switchWorkspace, type User } from "./api";
import { useData } from "./data";
import { Dialog, ErrorText, Field, Form } from "./ui";

type Workspace = {
  id: number;
  name: string;
  description: string;
  catalog_open: boolean;
  manages: boolean;
  members: number;
  items: number;
  jobs: number;
};

type MemberRole = "admin" | "editor" | "viewer";
type Member = { id: number; name: string; email: string; active: boolean; admin: boolean; role: MemberRole | null };
type Members = { members: Member[]; others: { id: number; name: string; email: string }[] };

type Part = { name: string; kind?: string; open: boolean; chosen: boolean };
type Catalog = { catalog_open: boolean; schemas: Part[]; connections: Part[] };

const ROLES: { value: MemberRole; label: string }[] = [
  { value: "viewer", label: "Viewer" },
  { value: "editor", label: "Editor" },
  { value: "admin", label: "Admin of this workspace" },
];

const count = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

/** All workspaces, for the admins of LakeDojo. */
export function WorkspacesPage({ user, onChanged }: { user: User; onChanged: () => void }) {
  const { data, error, reload } = useData<Workspace[]>("/workspaces");
  const [adding, setAdding] = useState(false);
  const navigate = useNavigate();
  return (
    <>
      <div className="title-row">
        <h1>Workspaces</h1>
        <button className="primary" onClick={() => setAdding(true)}>
          <Plus size={18} /> New workspace
        </button>
      </div>
      <p className="muted">
        Each workspace has its own members, folders, queries, notebooks, dashboards, apps and jobs. The catalog is
        the same for all of them, and you choose which parts of it each workspace can reach.
      </p>
      <ErrorText>{error}</ErrorText>
      {data && (
        <div className="card table">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Members</th>
                <th>Made in it</th>
                <th>Catalog</th>
              </tr>
            </thead>
            <tbody>
              {data.map((workspace) => (
                <tr key={workspace.id}>
                  <td>
                    <Link to={`/workspaces/${workspace.id}`}>{workspace.name}</Link>{" "}
                    {workspace.id === user.workspace && <span className="tag">you are here</span>}
                    {workspace.description && <small className="muted">{workspace.description}</small>}
                  </td>
                  <td>{workspace.members}</td>
                  <td>
                    {count(workspace.items, "item")}, {count(workspace.jobs, "job")}
                  </td>
                  <td>{workspace.catalog_open ? "Open" : "Closed, with exceptions"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {adding && (
        <Dialog title="New workspace" onClose={() => setAdding(false)}>
          <Form
            submit="Create"
            onCancel={() => setAdding(false)}
            action={async ({ name, description, catalog }) => {
              const made = await api<Workspace>("/workspaces", "POST", {
                name,
                description,
                catalog_open: catalog === "open",
              });
              setAdding(false);
              reload();
              onChanged();
              navigate(`/workspaces/${made.id}`);
            }}
          >
            <Field label="Name" name="name" maxLength={60} autoComplete="off" autoFocus required />
            <Field label="What is it for? (optional)" name="description" maxLength={500} autoComplete="off" />
            <fieldset>
              <legend>Catalog</legend>
              <label className="choice">
                <input type="radio" name="catalog" value="open" defaultChecked />
                <span>
                  Open
                  <small className="muted">
                    People here reach every schema and connection that they have rights on. You can close some.
                  </small>
                </span>
              </label>
              <label className="choice">
                <input type="radio" name="catalog" value="closed" />
                <span>
                  Closed
                  <small className="muted">People here reach only the schemas and connections that you open.</small>
                </span>
              </label>
            </fieldset>
          </Form>
        </Dialog>
      )}
    </>
  );
}

/** One workspace: its members, and for admins of LakeDojo also its catalog. */
export function WorkspacePage({ user, onChanged }: { user: User; onChanged: () => void }) {
  const id = Number(useParams().id);
  const { data, error, reload } = useData<Workspace[]>("/workspaces");
  const [open, setOpen] = useState<"rename" | "remove">();
  const workspace = data?.find((one) => one.id === id);
  if (error) return <ErrorText>{error}</ErrorText>;
  if (!data) return null;
  if (!workspace?.manages)
    return (
      <>
        <h1>Workspace</h1>
        <p>This workspace does not exist, or you are not an admin of it.</p>
      </>
    );
  const changed = () => {
    reload();
    onChanged();
  };
  return (
    <>
      {user.admin && (
        <p className="folder-path">
          <Link to="/workspaces">Workspaces</Link>
        </p>
      )}
      <div className="title-row">
        <h1>{workspace.name}</h1>
        <div className="buttons">
          {workspace.id !== user.workspace && (
            <button onClick={() => switchWorkspace(workspace.id)}>Work in this workspace</button>
          )}
          <button onClick={() => setOpen("rename")}>Rename</button>
          {user.admin && (
            <button onClick={() => setOpen("remove")} disabled={data.length < 2} title={data.length < 2 ? "LakeDojo needs one workspace" : undefined}>
              <Trash2 size={16} /> Remove
            </button>
          )}
        </div>
      </div>
      {workspace.description && <p className="muted">{workspace.description}</p>}
      <MembersOf workspace={workspace} me={user} />
      {user.admin && <CatalogOf workspace={workspace} onChanged={reload} />}
      {open === "rename" && (
        <Dialog title="Rename workspace" onClose={() => setOpen(undefined)}>
          <Form
            submit="Save"
            onCancel={() => setOpen(undefined)}
            action={async ({ name, description }) => {
              await api(`/workspaces/${id}`, "PATCH", { name, description });
              setOpen(undefined);
              changed();
            }}
          >
            <Field label="Name" name="name" maxLength={60} autoComplete="off" defaultValue={workspace.name} required />
            <Field
              label="What is it for? (optional)"
              name="description"
              maxLength={500}
              autoComplete="off"
              defaultValue={workspace.description}
            />
          </Form>
        </Dialog>
      )}
      {open === "remove" && <RemoveDialog workspace={workspace} me={user} others={data} onClose={() => setOpen(undefined)} />}
    </>
  );
}

function RemoveDialog({
  workspace,
  me,
  others,
  onClose,
}: {
  workspace: Workspace;
  me: User;
  others: Workspace[];
  onClose: () => void;
}) {
  return (
    <Dialog title={`Remove ${workspace.name}?`} onClose={onClose}>
      <Form
        submit="Remove workspace"
        danger
        onCancel={onClose}
        action={async ({ name }) => {
          await api(`/workspaces/${workspace.id}`, "DELETE", { name });
          // The tab may stand in the workspace that is gone now.
          const next = workspace.id === me.workspace ? others.find((one) => one.id !== workspace.id)!.id : me.workspace!;
          await switchWorkspace(next, "/workspaces");
        }}
      >
        <p>
          This deletes everything that was made in it: {count(workspace.items, "item")} (queries, notebooks,
          dashboards and apps), {count(workspace.jobs, "job")}, alerts and chats with Shifu. It can't be undone.
        </p>
        <p className="muted">The tables stay, because the catalog belongs to all workspaces. People keep their accounts.</p>
        <Field
          label={`Type “${workspace.name}” to remove it`}
          name="name"
          autoComplete="off"
          pattern={workspace.name.replace(/[.*+?^${}()|[\]\\\/-]/g, "\\$&")}
          required
        />
      </Form>
    </Dialog>
  );
}

function MembersOf({ workspace, me }: { workspace: Workspace; me: User }) {
  const path = `/workspaces/${workspace.id}/members`;
  const { data, error, reload } = useData<Members>(path);
  const [problem, setProblem] = useState("");
  const [role, setRole] = useState<MemberRole>("editor");
  const save = (person: number, as: MemberRole | null) =>
    (as ? api(`${path}/${person}`, "PUT", { role: as }) : api(`${path}/${person}`, "DELETE")).then(
      () => {
        setProblem("");
        reload();
      },
      (e) => setProblem(messageOf(e)),
    );
  return (
    <>
      <div className="title-row section">
        <h2>Members</h2>
      </div>
      <ErrorText>{error || problem}</ErrorText>
      {data && (
        <div className="card table">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Role here</th>
                <th>
                  <span className="hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {data.members.map((person) => (
                <tr key={person.id} className={person.active ? "" : "off"}>
                  <td>
                    {person.name}
                    <small className="muted">{person.email}</small>
                  </td>
                  <td>
                    {person.admin ? (
                      <span className="tag" title="Admins of LakeDojo are in every workspace">
                        admin of LakeDojo
                      </span>
                    ) : (
                      <select
                        aria-label={`Role of ${person.name}`}
                        value={person.role ?? "viewer"}
                        disabled={person.id === me.id}
                        onChange={(e) => save(person.id, e.target.value as MemberRole)}
                      >
                        {ROLES.map(({ value, label }) => (
                          <option key={value} value={value}>
                            {label}
                          </option>
                        ))}
                      </select>
                    )}
                    {!person.active && <small className="muted">Account turned off</small>}
                  </td>
                  <td>
                    {!person.admin && person.id !== me.id && (
                      <button aria-label={`Remove ${person.name}`} onClick={() => save(person.id, null)}>
                        Remove
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.others.length > 0 && (
        <p className="add-member">
          <select
            aria-label="Add a member"
            value=""
            onChange={(e) => e.target.value && save(Number(e.target.value), role)}
          >
            <option value="">Add a person…</option>
            {data.others.map((person) => (
              <option key={person.id} value={person.id}>
                {person.name} ({person.email})
              </option>
            ))}
          </select>{" "}
          <select aria-label="Role of the new member" value={role} onChange={(e) => setRole(e.target.value as MemberRole)}>
            {ROLES.map(({ value, label }) => (
              <option key={value} value={value}>
                as {label.toLowerCase()}
              </option>
            ))}
          </select>
        </p>
      )}
      <p className="muted">
        Removing someone keeps what they made here. Their jobs and alerts stop working until they are back.
        {me.admin ? " New accounts are made under Users." : " An admin of LakeDojo makes new accounts."}
      </p>
    </>
  );
}

function CatalogOf({ workspace, onChanged }: { workspace: Workspace; onChanged: () => void }) {
  const path = `/workspaces/${workspace.id}/catalog`;
  const { data, error, reload } = useData<Catalog>(path);
  const [problem, setProblem] = useState("");
  const save = (change: object) =>
    api(path, "PUT", change).then(
      () => {
        setProblem("");
        reload();
        onChanged();
      },
      (e) => setProblem(messageOf(e)),
    );
  const rows = (kind: "schemas" | "connections", parts: Part[]) =>
    parts.map((part) => (
      <tr key={`${kind} ${part.name}`}>
        <td>
          {part.name} <span className="tag">{kind === "schemas" ? "schema" : part.kind}</span>
        </td>
        <td>
          <select
            aria-label={`${part.name} in this workspace`}
            value={part.chosen ? (part.open ? "open" : "closed") : ""}
            onChange={(e) =>
              save({ [kind]: { [part.name]: e.target.value === "" ? null : e.target.value === "open" } })
            }
          >
            <option value="">{data?.catalog_open ? "Open, like the rest" : "Closed, like the rest"}</option>
            <option value="open">Open</option>
            <option value="closed">Closed</option>
          </select>
        </td>
      </tr>
    ));
  return (
    <>
      <div className="title-row section">
        <h2>Catalog</h2>
      </div>
      <p className="muted">
        What is closed here can't be reached from this workspace by anyone, also not by admins, whatever rights
        they have on it. What is open still needs the usual rights on the schema or connection.
      </p>
      <ErrorText>{error || problem}</ErrorText>
      {data && (
        <>
          <label className="field catalog-rest">
            <b>Schemas and connections without a choice of their own, also new ones</b>
            <select
              value={data.catalog_open ? "open" : "closed"}
              onChange={(e) => save({ catalog_open: e.target.value === "open" })}
            >
              <option value="open">Open in this workspace</option>
              <option value="closed">Closed in this workspace</option>
            </select>
          </label>
          {data.schemas.length + data.connections.length > 0 ? (
            <div className="card table">
              <table>
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>In this workspace</th>
                  </tr>
                </thead>
                <tbody>
                  {rows("schemas", data.schemas)}
                  {rows("connections", data.connections)}
                </tbody>
              </table>
            </div>
          ) : (
            <p>There are no schemas or connections yet.</p>
          )}
        </>
      )}
    </>
  );
}
