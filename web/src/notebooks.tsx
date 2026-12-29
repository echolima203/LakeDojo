import { BookOpen, FileUp, Plus } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { api } from "./api";
import { type Folder, type Item, type SavedItem, useData } from "./data";
import { Dialog, ErrorText, Field, Form } from "./ui";
import { FolderField } from "./workspace";

const FIRST_CELLS = [
  { id: "first", type: "sql", source: "", name: "df" },
  { id: "second", type: "python", source: "", name: "" },
];

export function NotebooksPage() {
  const { data: items, error } = useData<Item[]>("/items");
  const [params, setParams] = useSearchParams();
  const [creating, setCreating] = useState(params.has("new"));
  const [importing, setImporting] = useState(false);
  const notebooks = (items ?? [])
    .filter((item) => item.kind === "notebook")
    .sort((a, b) => (b.opened_at ?? "").localeCompare(a.opened_at ?? ""));
  const newButton = (
    <div className="buttons">
      <button onClick={() => setImporting(true)}>
        <FileUp size={18} /> Import
      </button>
      <button className="primary" onClick={() => setCreating(true)}>
        <Plus size={18} /> New notebook
      </button>
    </div>
  );

  return (
    <>
      {items && notebooks.length === 0 ? (
        <section className="empty">
          <BookOpen size={36} />
          <h1>Notebooks</h1>
          <p>Get data with SQL, work on it in Python or Rust, and explain it in text, all on one page.</p>
          {newButton}
        </section>
      ) : (
        <>
          <div className="title-row">
            <h1>Notebooks</h1>
            {newButton}
          </div>
          <ErrorText>{error}</ErrorText>
          {notebooks.length > 0 && (
            <ul className="card list">
              {notebooks.map((item) => (
                <li key={item.id}>
                  <BookOpen size={18} />
                  <span className="grow">
                    <Link to={`/notebooks/${item.id}`}>{item.name}</Link>
                    <small className="muted">
                      {item.access === "manage" ? (item.shared ? "Shared · " : "") : `By ${item.owner} · `}
                      Changed {new Date(item.updated_at).toLocaleDateString()}
                    </small>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {importing && <ImportNotebook onCancel={() => setImporting(false)} />}
      {creating && (
        <NewNotebook
          onCancel={() => {
            setCreating(false);
            setParams({}, { replace: true });
          }}
        />
      )}
    </>
  );
}

function NewNotebook({ onCancel }: { onCancel: () => void }) {
  const folders = useData<Folder[]>("/folders");
  const navigate = useNavigate();
  return (
    <Dialog title="New notebook" onClose={onCancel}>
      <Form
        submit="Create"
        onCancel={onCancel}
        action={async (values) => {
          const made = await api<SavedItem>("/items", "POST", {
            kind: "notebook",
            name: values.name,
            content: JSON.stringify({ cells: FIRST_CELLS }),
            folder_id: values.folder ? Number(values.folder) : null,
          });
          navigate(`/notebooks/${made.id}`, { replace: true });
        }}
      >
        <Field label="Name" name="name" maxLength={200} autoComplete="off" autoFocus required />
        <FolderField folders={folders.data ?? []} />
      </Form>
    </Dialog>
  );
}

function ImportNotebook({ onCancel }: { onCancel: () => void }) {
  const folders = useData<Folder[]>("/folders");
  const navigate = useNavigate();
  const [file, setFile] = useState<File>();
  const [name, setName] = useState("");
  const [made, setMade] = useState<{ id: number; notes: string[] }>();
  const open = (id: number) => navigate(`/notebooks/${id}`);

  if (made)
    return (
      <Dialog title="Your notebook is here" onClose={() => open(made.id)}>
        <Form submit="Open the notebook" action={async () => open(made.id)}>
          <p>A few things to know before you run it:</p>
          <ul className="import-notes">
            {made.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </Form>
      </Dialog>
    );
  return (
    <Dialog title="Import a notebook" onClose={onCancel}>
      <Form
        submit="Import"
        onCancel={onCancel}
        action={async (values) => {
          if (!file) throw new Error("Choose a file first.");
          const answer = await api<{ id: number; notes: string[] }>("/notebooks/import", "POST", {
            name,
            text: await file.text(),
            folder_id: values.folder ? Number(values.folder) : null,
          });
          if (answer.notes.length) setMade(answer);
          else open(answer.id);
        }}
      >
        <Field
          label="File"
          type="file"
          accept=".ipynb,.py,.sql,.scala"
          hint="A Jupyter notebook (.ipynb), or one from Databricks: IPython notebook or Source file. Results in the file are left out."
          onChange={(event) => {
            const chosen = event.target.files?.[0];
            setFile(chosen);
            if (chosen) setName(chosen.name.replace(/\.\w+$/, ""));
          }}
          required
        />
        <Field
          label="Name"
          value={name}
          onChange={(event) => setName(event.target.value)}
          maxLength={200}
          autoComplete="off"
          required
        />
        <FolderField folders={folders.data ?? []} />
      </Form>
    </Dialog>
  );
}
