import { ChevronRight, FolderClosed, FolderGit2, FolderInput, FolderPlus, Pencil, Plus, Star, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { api, messageOf, type User } from "./api";
import { type Folder, folderPaths, type Item, itemLink, useData } from "./data";
import { AddGitDialog, GitBar, type GitFolder } from "./git";
import { ItemIcon } from "./item-icon";
import { DeleteDialog, Dialog, ErrorText, Field, Form, TO_TRASH } from "./ui";

const VIEWS = { mine: "My files", shared: "Shared with me", favorites: "Favorites", recent: "Recent" };
type View = keyof typeof VIEWS;

const EMPTY: Record<View, string> = {
  mine: "Nothing here yet. Save a query, or make a notebook or a dashboard.",
  shared: "Nobody has shared anything with you yet.",
  favorites: "No favorites yet. Use the star next to a name.",
  recent: "What you open will show up here.",
};

type Open =
  | { what: "new-folder" | "git" }
  | { what: "rename-folder" | "delete-folder"; folder: Folder }
  | { what: "rename" | "move" | "delete"; item: Item };

export function byRecent(items: Item[]): Item[] {
  return items
    .filter((item) => item.opened_at)
    .sort((a, b) => b.opened_at!.localeCompare(a.opened_at!))
    .slice(0, 20);
}

export function WorkspacePage({ user }: { user: User }) {
  const [params] = useSearchParams();
  const view = (Object.keys(VIEWS) as View[]).find((v) => v === params.get("view")) ?? "mine";
  const items = useData<Item[]>("/items");
  const folders = useData<Folder[]>("/folders");
  // Viewers can't have Git folders, and the server says so.
  const gits = useData<GitFolder[]>("/git");
  const [open, setOpen] = useState<Open>();
  const [error, setError] = useState("");

  const problem = error || items.error || folders.error;
  if (!items.data || !folders.data)
    return (
      <>
        <h1>Workspace</h1>
        <ErrorText>{problem}</ErrorText>
      </>
    );

  const here = folders.data.find((f) => f.id === Number(params.get("folder")));

  const git = (id?: number) => gits.data?.find((one) => one.folder_id === id);
  const followed = view === "mine" ? followedBy(here) : undefined;

  /** The Git folder that this folder is in, or is itself. */
  function followedBy(folder?: Folder): GitFolder | undefined {
    return folder && (git(folder.id) ?? followedBy(folders.data!.find((f) => f.id === folder.parent_id)));
  }

  const inside = view === "mine" ? folders.data.filter((f) => f.parent_id === (here?.id ?? null)) : [];
  const shown = {
    mine: () => items.data!.filter((i) => i.access === "manage" && i.folder_id === (here?.id ?? null)),
    shared: () => items.data!.filter((i) => i.access !== "manage"),
    favorites: () => items.data!.filter((i) => i.favorite),
    recent: () => byRecent(items.data!),
  }[view]();

  function close(changed = true) {
    setOpen(undefined);
    if (changed) {
      items.reload();
      folders.reload();
      gits.reload();
    }
  }

  async function star(item: Item) {
    setError("");
    try {
      await api(`/items/${item.id}/favorite`, "PUT", { favorite: !item.favorite });
      items.reload();
    } catch (e) {
      setError(messageOf(e));
    }
  }

  return (
    <>
      <div className="title-row">
        <h1>Workspace</h1>
        <div className="buttons">
          {view === "mine" && !followed && user.role !== "viewer" && (
            <button onClick={() => setOpen({ what: "git" })}>
              <FolderGit2 size={18} /> Add Git folder
            </button>
          )}
          {view === "mine" && (
            <button onClick={() => setOpen({ what: "new-folder" })}>
              <FolderPlus size={18} /> New folder
            </button>
          )}
          <Link to="/notebooks?new" className="button">
            <Plus size={18} /> New notebook
          </Link>
          <Link to="/sql" className="button primary">
            <Plus size={18} /> New query
          </Link>
        </div>
      </div>
      <nav className="switch" aria-label="Workspace">
        {(Object.keys(VIEWS) as View[]).map((v) => (
          <Link key={v} to={`/workspace?view=${v}`} className="button" aria-current={v === view ? "page" : undefined}>
            {VIEWS[v]}
          </Link>
        ))}
        <Link to="/trash" className="button">
          Trash
        </Link>
      </nav>
      <ErrorText>{problem}</ErrorText>
      {here && view === "mine" && <Path steps={stepsTo(folders.data, here.parent_id)} name={here.name} />}
      {followed && <GitBar key={followed.folder_id} folder={followed} items={items.data} onChanged={close} />}
      {inside.length + shown.length === 0 ? (
        <p className="muted">{here && view === "mine" ? "This folder is empty." : EMPTY[view]}</p>
      ) : (
        <ul className="card list">
          {inside.map((folder) => (
            <li key={`f${folder.id}`}>
              {git(folder.id) ? <FolderGit2 size={18} /> : <FolderClosed size={18} />}
              <span className="grow">
                <Link to={`/workspace?folder=${folder.id}`}>{folder.name}</Link>
              </span>
              <button
                className="icon"
                title="Rename"
                aria-label={`Rename ${folder.name}`}
                onClick={() => setOpen({ what: "rename-folder", folder })}
              >
                <Pencil size={18} />
              </button>
              <button
                className="icon"
                title="Delete"
                aria-label={`Delete ${folder.name}`}
                onClick={() => setOpen({ what: "delete-folder", folder })}
              >
                <Trash2 size={18} />
              </button>
            </li>
          ))}
          {shown.map((item) => (
            <li key={item.id}>
              <ItemIcon kind={item.kind} />
              <span className="grow">
                <Link to={itemLink(item)}>{item.name}</Link>
                <small className="muted">
                  {item.access === "manage" ? (item.shared ? "Shared · " : "") : `By ${item.owner} · `}
                  Changed {new Date(item.updated_at).toLocaleDateString()}
                </small>
              </span>
              <button
                className="icon"
                aria-pressed={item.favorite}
                title={item.favorite ? "Remove from favorites" : "Add to favorites"}
                aria-label={`Favorite ${item.name}`}
                onClick={() => star(item)}
              >
                <Star size={18} fill={item.favorite ? "currentColor" : "none"} />
              </button>
              {item.access === "manage" && view === "mine" && (
                <>
                  <button
                    className="icon"
                    title="Rename"
                    aria-label={`Rename ${item.name}`}
                    onClick={() => setOpen({ what: "rename", item })}
                  >
                    <Pencil size={18} />
                  </button>
                  <button
                    className="icon"
                    title="Move to a folder"
                    aria-label={`Move ${item.name}`}
                    onClick={() => setOpen({ what: "move", item })}
                  >
                    <FolderInput size={18} />
                  </button>
                  <button
                    className="icon"
                    title="Delete"
                    aria-label={`Delete ${item.name}`}
                    onClick={() => setOpen({ what: "delete", item })}
                  >
                    <Trash2 size={18} />
                  </button>
                </>
              )}
            </li>
          ))}
        </ul>
      )}

      {open?.what === "git" && <AddGitDialog parent={here?.id ?? null} onDone={(added) => close(!!added)} />}
      {open?.what === "new-folder" && (
        <NameDialog
          title="New folder"
          onCancel={() => close(false)}
          save={(name) => api("/folders", "POST", { name, parent_id: here?.id ?? null }).then(() => close())}
        />
      )}
      {open?.what === "rename-folder" && (
        <NameDialog
          title="Rename folder"
          name={open.folder.name}
          onCancel={() => close(false)}
          save={(name) => api(`/folders/${open.folder.id}`, "PATCH", { name }).then(() => close())}
        />
      )}
      {open?.what === "rename" && (
        <NameDialog
          title={`Rename ${open.item.kind}`}
          name={open.item.name}
          onCancel={() => close(false)}
          save={(name) =>
            api(`/items/${open.item.id}`, "PATCH", { name, version: open.item.version }).then(() => close())
          }
        />
      )}
      {open?.what === "move" && (
        <Dialog title={`Move ${open.item.name}`} onClose={() => close(false)}>
          <Form
            submit="Move"
            onCancel={() => close(false)}
            action={async ({ folder }) => {
              await api(`/items/${open.item.id}/folder`, "PUT", { folder_id: folder ? Number(folder) : null });
              close();
            }}
          >
            <FolderField folders={folders.data} current={open.item.folder_id} />
          </Form>
        </Dialog>
      )}
      {open?.what === "delete" && (
        <DeleteDialog what={open.item.name} path={`/items/${open.item.id}`} note={TO_TRASH} onDone={close} />
      )}
      {open?.what === "delete-folder" && (
        <DeleteDialog what={open.folder.name} path={`/folders/${open.folder.id}`} onDone={close} />
      )}
    </>
  );
}

type Step = { name: string; link: string };

/** The folders from the top down to this one. */
function stepsTo(folders: Folder[], id: number | null): Step[] {
  const folder = folders.find((f) => f.id === id);
  return folder
    ? [...stepsTo(folders, folder.parent_id), { name: folder.name, link: `/workspace?folder=${folder.id}` }]
    : [];
}

function Path({ steps, name }: { steps: Step[]; name: string }) {
  return (
    <nav className="path folder-path" aria-label="Path">
      <Link to="/workspace">Workspace</Link>
      {steps.map((step) => (
        <span key={step.link}>
          <ChevronRight size={14} />
          <Link to={step.link}>{step.name}</Link>
        </span>
      ))}
      <span aria-current="page">
        <ChevronRight size={14} />
        {name}
      </span>
    </nav>
  );
}

/** Where a query, notebook or dashboard is in the workspace. Folders are personal, so only the owner sees theirs. */
export function ItemPath({ item }: { item: Item }) {
  const folders = useData<Folder[]>("/folders");
  const steps =
    item.access === "manage"
      ? stepsTo(folders.data ?? [], item.folder_id)
      : [{ name: "Shared with me", link: "/workspace?view=shared" }];
  return <Path steps={steps} name={item.name} />;
}

function NameDialog({
  title,
  name,
  save,
  onCancel,
}: {
  title: string;
  name?: string;
  save: (name: string) => Promise<void>;
  onCancel: () => void;
}) {
  return (
    <Dialog title={title} onClose={onCancel}>
      <Form submit={name ? "Rename" : "Create"} onCancel={onCancel} action={(values) => save(values.name)}>
        <Field label="Name" name="name" defaultValue={name} maxLength={200} autoComplete="off" autoFocus required />
      </Form>
    </Dialog>
  );
}

export function FolderField({ folders, current }: { folders: Folder[]; current?: number | null }) {
  return (
    <label className="field">
      <b>Folder</b>
      <select key={folders.length} name="folder" defaultValue={current ?? ""}>
        <option value="">My files</option>
        {folderPaths(folders).map(({ id, path }) => (
          <option key={id} value={id}>
            {path}
          </option>
        ))}
      </select>
    </label>
  );
}
