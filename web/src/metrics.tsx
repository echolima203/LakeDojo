import { Pencil, Plus, Sigma, SquareTerminal, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, type User } from "./api";
import { useData } from "./data";
import { moment } from "./jobs";
import { DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";

type Metric = {
  id: number;
  name: string;
  also: string;
  meaning: string;
  sql: string;
  /** Tables as schema and name, with the connection before it when it is connected. */
  reads: string[][];
  updated_by: string | null;
  updated_at: string;
};

/** How numbers are calculated here. */
export function MetricsPage({ user }: { user: User }) {
  const { data: metrics, error, reload } = useData<Metric[]>("/metrics");
  const [dialog, setDialog] = useState<{ edit?: Metric } | { delete: Metric }>();
  const navigate = useNavigate();
  const isAdmin = user.role === "admin";
  const close = (changed: boolean) => {
    setDialog(undefined);
    if (changed) reload();
  };
  const newButton = isAdmin && (
    <button className="primary" onClick={() => setDialog({})}>
      <Plus size={18} /> New metric
    </button>
  );
  return (
    <>
      <p className="path">
        <Link to="/catalog">Catalog</Link>
      </p>
      {metrics?.length === 0 ? (
        <section className="empty">
          <Sigma size={36} />
          <h1>Agreed metrics</h1>
          <p>
            Write down once how a number such as revenue is calculated. Then Shifu and everyone here get the same answer.
            {!isAdmin && " An admin can add them. You see those whose tables you can read."}
          </p>
          {newButton}
        </section>
      ) : (
        <>
          <div className="title-row">
            <h1>Agreed metrics</h1>
            {newButton}
          </div>
          <p className="muted">Shifu uses these when a question is about one of them.</p>
          <ErrorText>{error}</ErrorText>
          {metrics?.map((metric) => (
            <section key={metric.id} className="card pad metric">
              <div className="title-row">
                <h2>{metric.name}</h2>
                <div className="buttons">
                  <button onClick={() => navigate("/sql", { state: { text: metric.sql } })}>
                    <SquareTerminal size={18} /> Open in SQL editor
                  </button>
                  {isAdmin && (
                    <>
                      <button
                        className="icon"
                        title="Edit"
                        aria-label={`Edit ${metric.name}`}
                        onClick={() => setDialog({ edit: metric })}
                      >
                        <Pencil size={16} />
                      </button>
                      <button
                        className="icon"
                        title="Delete"
                        aria-label={`Delete ${metric.name}`}
                        onClick={() => setDialog({ delete: metric })}
                      >
                        <Trash2 size={16} />
                      </button>
                    </>
                  )}
                </div>
              </div>
              <p>{metric.meaning}</p>
              {metric.also && <p className="muted">Also called: {metric.also}</p>}
              <pre className="kept">{metric.sql}</pre>
              <small className="muted">
                Reads {metric.reads.map((read) => read.join(".")).join(", ")} · changed {moment(metric.updated_at)}
                {metric.updated_by && ` by ${metric.updated_by}`}
              </small>
            </section>
          ))}
        </>
      )}
      {dialog &&
        ("delete" in dialog ? (
          <DeleteDialog what={dialog.delete.name} path={`/metrics/${dialog.delete.id}`} onDone={close} />
        ) : (
          <MetricDialog metric={dialog.edit} onDone={close} />
        ))}
    </>
  );
}

function MetricDialog({ metric, onDone }: { metric?: Metric; onDone: (changed: boolean) => void }) {
  const [saved, setSaved] = useState<{ value: string | null }>();
  if (saved)
    return (
      <Dialog title="Saved" onClose={() => onDone(true)}>
        <p>{saved.value === null ? "It has no value at the moment." : `Its first value now is ${saved.value}.`}</p>
        <div className="actions">
          <button className="primary" autoFocus onClick={() => onDone(true)}>
            OK
          </button>
        </div>
      </Dialog>
    );
  return (
    <Dialog title={metric ? "Edit metric" : "New metric"} onClose={() => onDone(false)}>
      <Form
        submit="Save"
        onCancel={() => onDone(false)}
        action={async ({ name, also, meaning, sql }) => {
          const body = { name, also, meaning, sql };
          setSaved(await (metric ? api(`/metrics/${metric.id}`, "PUT", body) : api("/metrics", "POST", body)));
        }}
      >
        <Field
          label="Name"
          name="name"
          defaultValue={metric?.name}
          placeholder="Revenue"
          maxLength={80}
          autoComplete="off"
          autoFocus
          required
        />
        <Field
          label="Other names (optional)"
          name="also"
          defaultValue={metric?.also}
          placeholder="turnover, sales"
          hint="So that Shifu knows what is meant."
          maxLength={200}
          autoComplete="off"
        />
        <Field
          label="What it means"
          name="meaning"
          defaultValue={metric?.meaning}
          placeholder="All paid orders, without tax and without returns"
          maxLength={500}
          autoComplete="off"
          required
        />
        <div className="field">
          <label htmlFor="metric-sql">SQL that calculates it</label>
          <textarea
            id="metric-sql"
            name="sql"
            className="sql-text"
            rows={5}
            maxLength={2_000}
            spellCheck={false}
            defaultValue={metric?.sql}
            placeholder={"SELECT sum(amount) AS revenue\nFROM shop.orders\nWHERE status = 'paid'"}
            aria-describedby="metric-sql-hint"
            required
          />
          <small id="metric-sql-hint" className="muted">
            For everything together. Shifu adds a period or a group itself. LakeDojo runs it once when you save.
          </small>
        </div>
      </Form>
    </Dialog>
  );
}
