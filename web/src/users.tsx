import { UserPlus } from "lucide-react";
import { useEffect, useState } from "react";
import { api, messageOf, type Role, type User } from "./api";
import { PASSWORD_HINT } from "./auth";
import { useData } from "./data";
import type { SsoDoor } from "./sso";
import { Dialog, Field, Form } from "./ui";

const roles: { value: Role; label: string; about: string }[] = [
  { value: "viewer", label: "Viewer", about: "Can look at shared items in this workspace." },
  { value: "editor", label: "Editor", about: "Can also create and change items in this workspace." },
  {
    value: "admin",
    label: "Admin of LakeDojo",
    about: "Is in every workspace, and manages people, workspaces and settings.",
  },
];

/** An account as an admin sees it. The role is the one in the workspace where the admin works. */
type Account = Omit<User, "role"> & { role: Role | null; workspaces: { id: number; name: string; role: string }[] };

function RolePicker({ value, workspace }: { value: Role | null; workspace: string | null }) {
  return (
    <fieldset>
      <legend>Role in {workspace}</legend>
      {roles.map((role) => (
        <label key={role.value} className="choice">
          <input type="radio" name="role" value={role.value} defaultChecked={role.value === value} />
          <span>
            {role.label}
            <small className="muted">{role.about}</small>
          </span>
        </label>
      ))}
    </fieldset>
  );
}

export function UsersPage({ me, onMeChanged }: { me: User; onMeChanged: () => void }) {
  const [users, setUsers] = useState<Account[]>();
  const [error, setError] = useState("");
  const [open, setOpen] = useState<"new" | Account>();
  const sso = useData<SsoDoor>("/sso/sign-in").data?.on ?? false;

  const load = () =>
    api<Account[]>("/users").then(
      (list) => {
        setUsers(list);
        setError("");
      },
      (e) => setError(messageOf(e)),
    );
  useEffect(() => void load(), []);

  function saved(user: Account) {
    setOpen(undefined);
    load();
    if (user.id === me.id) onMeChanged();
  }

  return (
    <>
      <div className="title-row">
        <h1>Users</h1>
        <button className="primary" onClick={() => setOpen("new")}>
          <UserPlus size={18} /> Add user
        </button>
      </div>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {users && (
        <div className="card table">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Role in {me.workspace_name}</th>
                <th>Workspaces</th>
                <th>Last sign-in</th>
                <th>
                  <span className="hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {users.map((user) => (
                <tr key={user.id} className={user.active ? "" : "off"}>
                  <td>
                    {user.name}
                    <small className="muted">{user.email}</small>
                  </td>
                  <td>
                    <span className="tag">
                      {!user.active ? "turned off" : user.admin ? "admin of LakeDojo" : (user.role ?? "not here")}
                    </span>
                  </td>
                  <td>{user.admin ? "All" : user.workspaces.map((one) => one.name).join(", ") || "None"}</td>
                  <td>{user.last_login_at ? new Date(user.last_login_at).toLocaleString() : "Never"}</td>
                  <td>
                    <button aria-label={`Edit ${user.name}`} onClick={() => setOpen(user)}>
                      Edit
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {open === "new" && (
        <Dialog title="Add user" onClose={() => setOpen(undefined)}>
          <Form
            submit="Add user"
            onCancel={() => setOpen(undefined)}
            action={async (values) =>
              saved(await api<Account>("/users", "POST", { ...values, password: values.password || null }))
            }
          >
            <Field label="Name" name="name" maxLength={100} autoComplete="off" required />
            <Field label="Email" name="email" type="email" autoComplete="off" required />
            <Field
              label={sso ? "Temporary password (optional)" : "Temporary password"}
              name="password"
              type="text"
              autoComplete="off"
              hint={
                sso
                  ? `Leave it empty for someone who signs in with single sign-on. ${PASSWORD_HINT}`
                  : `${PASSWORD_HINT} Give it to the person and ask them to change it.`
              }
              minLength={10}
              required={!sso}
            />
            <RolePicker value="viewer" workspace={me.workspace_name} />
          </Form>
        </Dialog>
      )}
      {open && open !== "new" && (
        <Dialog title={`Edit ${open.name}`} onClose={() => setOpen(undefined)}>
          <Form
            submit="Save"
            onCancel={() => setOpen(undefined)}
            action={async ({ name, role, password, active }) =>
              saved(
                await api<Account>(`/users/${open.id}`, "PATCH", {
                  name,
                  role,
                  active: active === "on",
                  password: password || undefined,
                }),
              )
            }
          >
            <Field label="Name" name="name" maxLength={100} autoComplete="off" defaultValue={open.name} required />
            <RolePicker value={open.role} workspace={me.workspace_name} />
            <small className="muted">Other workspaces: open one under Workspaces and choose its members.</small>
            <label className="choice">
              <input type="checkbox" name="active" defaultChecked={open.active} />
              <span>
                Can sign in
                <small className="muted">Turn this off when someone leaves. Their work is kept.</small>
              </span>
            </label>
            <Field
              label="New password (optional)"
              name="password"
              type="text"
              autoComplete="off"
              hint={`${PASSWORD_HINT} Leave it empty to keep the current one.`}
              minLength={10}
            />
          </Form>
        </Dialog>
      )}
    </>
  );
}
