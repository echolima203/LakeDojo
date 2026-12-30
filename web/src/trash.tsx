import { RotateCcw, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api, messageOf } from "./api";
import { TableIcon } from "./connected";
import { type Item, itemLink, NAME_HINT, NAME_RULES, useData } from "./data";
import { ItemIcon } from "./item-icon";
import { DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";

type Thrown = { id: number; name: string; deleted_at: string; deleted_by: string | null };
type ThrownItem = Thrown & { kind: Item["kind"] };
type ThrownTable = Thrown & { schema: string; is_view: boolean };
type Trash = { days: number; items: ThrownItem[]; tables: ThrownTable[] };

const day = (time: string) => new Date(time).toLocaleDateString([], { dateStyle: "medium" });

/** What was deleted, for as long as it can come back. */
export function TrashPage() {
  const { data, error, reload } = useData<Trash>("/trash");
  const [problem, setProblem] = useState("");
  const [back, setBack] = useState<{ text: string; link: string }>();
  const [deleting, setDeleting] = useState<{ what: string; path: string }>();
  const [renaming, setRenaming] = useState<ThrownTable>();

  async function restoreItem(item: ThrownItem) {
    setProblem("");
    try {
      await api(`/trash/items/${item.id}/restore`, "POST");
      setBack({ text: item.name, link: itemLink(item) });
      reload();
    } catch (e) {
      setProblem(messageOf(e));
    }
  }

  async function restoreTable(table: ThrownTable, name?: string) {
    const made = await api<{ schema: string; name: string }>(`/trash/tables/${table.id}/restore`, "POST", { name });
    setBack({ text: `${made.schema}.${made.name}`, link: `/catalog/${made.schema}/tables/${made.name}` });
    setProblem("");
    setRenaming(undefined);
    reload();
  }

  const about = ({ deleted_at, deleted_by }: Thrown) => (
    <small className="muted">
      Deleted {day(deleted_at)}
      {deleted_by && ` by ${deleted_by}`}, gone for good on{" "}
      {day(new Date(new Date(deleted_at).getTime() + data!.days * 86_400_000).toISOString())}
    </small>
  );
  const buttons = (name: string, restore: () => void, path: string) => (
    <>
      <button onClick={restore} aria-label={`Restore ${name}`}>
        <RotateCcw size={16} /> Restore
      </button>
      <button
        className="icon"
        title="Delete for good"
        aria-label={`Delete ${name} for good`}
        onClick={() => setDeleting({ what: `${name} for good`, path })}
      >
        <Trash2 size={18} />
      </button>
    </>
  );

  return (
    <>
      <h1>Trash</h1>
      <ErrorText>{problem || error}</ErrorText>
      {back && (
        <p role="status">
          <Link to={back.link}>{back.text}</Link> is back.
        </p>
      )}
      {data && (
        <p className="muted">
          Deleted things stay here for {data.days} days. You see your own queries, notebooks, dashboards and apps, and
          the tables of schemas that you may change.
        </p>
      )}
      {data && data.items.length + data.tables.length === 0 && <p>The trash is empty.</p>}
      {data && data.items.length > 0 && (
        <>
          <h2 className="section">Queries, notebooks, dashboards and apps</h2>
          <ul className="card list">
            {data.items.map((item) => (
              <li key={item.id}>
                <ItemIcon kind={item.kind} />
                <span className="grow">
                  {item.name}
                  {about(item)}
                </span>
                {buttons(item.name, () => restoreItem(item), `/trash/items/${item.id}`)}
              </li>
            ))}
          </ul>
        </>
      )}
      {data && data.tables.length > 0 && (
        <>
          <h2 className="section">Tables and views</h2>
          <ul className="card list">
            {data.tables.map((table) => (
              <li key={table.id}>
                <TableIcon view={table.is_view} />
                <span className="grow">
                  {table.schema}.{table.name}
                  {about(table)}
                </span>
                {buttons(
                  `${table.schema}.${table.name}`,
                  () =>
                    restoreTable(table).catch((e) => {
                      // Most often because the name is taken now, so another one is asked for.
                      setProblem(messageOf(e));
                      setRenaming(table);
                    }),
                  `/trash/tables/${table.id}`,
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      {renaming && (
        <Dialog title={`Restore ${renaming.name} with another name`} onClose={() => setRenaming(undefined)}>
          <Form
            submit="Restore"
            onCancel={() => setRenaming(undefined)}
            action={({ name }) => restoreTable(renaming, name)}
          >
            <p>{problem}</p>
            <Field
              label="Name"
              name="name"
              defaultValue={`${renaming.name}_old`}
              hint={NAME_HINT}
              autoComplete="off"
              autoFocus
              required
              {...NAME_RULES}
            />
          </Form>
        </Dialog>
      )}
      {deleting && (
        <DeleteDialog
          {...deleting}
          onDone={(deleted) => {
            setDeleting(undefined);
            if (deleted) reload();
          }}
        />
      )}
    </>
  );
}
