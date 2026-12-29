import { BellRing, CalendarClock, ChevronRight, Pause, Pencil, Play, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, messageOf, type User } from "./api";
import { useData } from "./data";
import { describe, moment, type Schedule, useFresh, useSchedule } from "./jobs";
import { type Notify, useNotify } from "./notify";
import { DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";

type State = "new" | "fine" | "raised" | "failed";
type Check = { id: number; state: State; value: string | null; error: string | null; created_at: string };

type Alert = {
  id: number;
  name: string;
  sql: string;
  column: string;
  compare: keyof typeof COMPARE;
  threshold: string;
  schedule: Schedule;
  zone: string;
  paused: boolean;
  next_run_at: string | null;
  notify: Notify;
  state: State;
  last_check: Check | null;
};

type AlertDetails = Alert & { checks: Check[]; busy: boolean };

const COMPARE = { above: "is above", below: "is below", equal: "is equal to", different: "is different from" };
const STATE: Record<State, string> = { new: "Not checked yet", fine: "Fine", raised: "Alert", failed: "Can't check" };

const StateTag = ({ state }: { state: State }) => <span className={`tag status ${state}`}>{STATE[state]}</span>;
const rule = (alert: Alert) => `When ${alert.column || "the value"} ${COMPARE[alert.compare]} ${alert.threshold}`;

export function AlertsPage({ user }: { user: User }) {
  const { data: alerts, error } = useData<Alert[]>("/alerts");
  const [creating, setCreating] = useState(false);
  const navigate = useNavigate();
  const newButton = user.role !== "viewer" && (
    <button className="primary" onClick={() => setCreating(true)}>
      <Plus size={18} /> New alert
    </button>
  );
  return (
    <>
      {alerts?.length === 0 ? (
        <section className="empty">
          <BellRing size={36} />
          <h1>Alerts</h1>
          <p>
            {user.role === "viewer"
              ? "Only editors and admins can make alerts."
              : "LakeDojo looks at a number for you, and tells you when it crosses a limit. Such as a stock below 100."}
          </p>
          {newButton}
        </section>
      ) : (
        <>
          <div className="title-row">
            <h1>Alerts</h1>
            {newButton}
          </div>
          <ErrorText>{error}</ErrorText>
          {alerts && (
            <div className="card table data">
              <table>
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Now</th>
                    <th className="number">Value</th>
                    <th>Tells you</th>
                    <th>Checks</th>
                  </tr>
                </thead>
                <tbody>
                  {alerts.map((alert) => (
                    <tr key={alert.id}>
                      <td>
                        <Link to={`/alerts/${alert.id}`}>{alert.name}</Link>
                      </td>
                      <td>
                        <StateTag state={alert.state} />
                      </td>
                      <td className="number">{alert.last_check?.value}</td>
                      <td>{rule(alert)}</td>
                      <td>{alert.paused ? "Paused" : describe(alert)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
      {creating && (
        <AlertDialog
          onDone={(id) => {
            setCreating(false);
            if (id) navigate(`/alerts/${id}`);
          }}
        />
      )}
    </>
  );
}

export function AlertPage({ user }: { user: User }) {
  const { id = "" } = useParams();
  const { data: alert, error, reload } = useFresh<AlertDetails>(`/alerts/${id}`, (one) => one.busy);
  const [dialog, setDialog] = useState<"edit" | "delete">();
  const [problem, setProblem] = useState("");
  const navigate = useNavigate();
  const canChange = user.role !== "viewer";

  async function act(path: string, method: string, body?: unknown) {
    setProblem("");
    try {
      await api(`/alerts/${id}${path}`, method, body);
      reload();
    } catch (e) {
      setProblem(messageOf(e));
    }
  }

  if (!alert) return <ErrorText>{error}</ErrorText>;
  return (
    <>
      <nav className="path folder-path" aria-label="Path">
        <Link to="/alerts">Alerts</Link>
        <span aria-current="page">
          <ChevronRight size={14} />
          {alert.name}
        </span>
      </nav>
      <div className="title-row">
        <div className="sql-name">
          <h1>{alert.name}</h1>
          <StateTag state={alert.state} />
        </div>
        <div className="buttons">
          <button className="icon" title="Delete" aria-label="Delete alert" onClick={() => setDialog("delete")}>
            <Trash2 size={18} />
          </button>
          {canChange && (
            <button onClick={() => setDialog("edit")}>
              <Pencil size={18} /> Edit
            </button>
          )}
          <button onClick={() => act("/paused", "PUT", { paused: !alert.paused })}>
            {alert.paused ? <CalendarClock size={18} /> : <Pause size={18} />}
            {alert.paused ? "Resume" : "Pause"}
          </button>
          {canChange && (
            <button className="primary" disabled={alert.busy} onClick={() => act("/check", "POST")}>
              <Play size={16} fill="currentColor" /> {alert.busy ? "Checking…" : "Check now"}
            </button>
          )}
        </div>
      </div>
      <ErrorText>{problem || error}</ErrorText>
      <p className="muted">
        {rule(alert)}. {describe(alert)}.{" "}
        {alert.paused ? "It is paused." : alert.next_run_at && `Next check: ${moment(alert.next_run_at)}.`}
      </p>
      <pre className="card pad kept">{alert.sql}</pre>

      <h2 className="section">Checks</h2>
      {alert.checks.length === 0 && <p className="muted">{alert.busy ? "The first check is running." : "None yet."}</p>}
      {alert.checks.length > 0 && (
        <div className="card table data">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Result</th>
                <th className="number">Value</th>
                <th>Error</th>
              </tr>
            </thead>
            <tbody>
              {alert.checks.map((check) => (
                <tr key={check.id}>
                  <td>{moment(check.created_at)}</td>
                  <td>
                    <StateTag state={check.state} />
                  </td>
                  <td className="number">{check.value}</td>
                  <td className="run-error" title={check.error ?? undefined}>
                    {check.error}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {dialog === "edit" && (
        <AlertDialog
          alert={alert}
          onDone={() => {
            setDialog(undefined);
            reload();
          }}
        />
      )}
      {dialog === "delete" && (
        <DeleteDialog
          what={alert.name}
          path={`/alerts/${id}`}
          onDone={(deleted) => {
            setDialog(undefined);
            if (deleted) navigate("/alerts");
          }}
        />
      )}
    </>
  );
}

function AlertDialog({ alert, onDone }: { alert?: Alert; onDone: (id?: number) => void }) {
  const schedule = useSchedule(alert, true);
  const notify = useNotify(alert?.notify, "When it goes off", "Also tell me when it is fine again");
  return (
    <Dialog title={alert ? "Edit alert" : "New alert"} onClose={() => onDone()}>
      <Form
        submit={alert ? "Save" : "Create"}
        onCancel={() => onDone()}
        action={async (values) => {
          const { name, sql, column, compare, threshold } = values;
          const body = { name, sql, column, compare, threshold, ...schedule.read(values), notify: notify.value };
          if (alert) {
            await api(`/alerts/${alert.id}`, "PUT", body);
            await api(`/alerts/${alert.id}/check`, "POST").catch(() => {});
            onDone(alert.id);
          } else onDone((await api<{ id: number }>("/alerts", "POST", body)).id);
        }}
      >
        <Field
          label="Name"
          name="name"
          defaultValue={alert?.name}
          placeholder="Low stock"
          maxLength={200}
          autoComplete="off"
          autoFocus
          required
        />
        <div className="field">
          <label htmlFor="alert-sql">SQL that finds the number</label>
          <textarea
            id="alert-sql"
            name="sql"
            className="sql-text"
            rows={4}
            spellCheck={false}
            defaultValue={alert?.sql}
            placeholder="SELECT min(in_stock) FROM sales.products"
            aria-describedby="alert-sql-hint"
            required
          />
          <small id="alert-sql-hint" className="muted">
            Only the first row counts. Use min, max, sum or count to look at many rows.
          </small>
        </div>
        <Field
          label="Column (optional)"
          name="column"
          defaultValue={alert?.column}
          hint="Leave this empty for the first one."
          autoComplete="off"
        />
        <div className="limit">
          <label className="field">
            <b>Tell me when it</b>
            <select name="compare" defaultValue={alert?.compare ?? "below"}>
              {Object.entries(COMPARE).map(([value, name]) => (
                <option key={value} value={value}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <Field
            label="This value"
            name="threshold"
            defaultValue={alert?.threshold}
            placeholder="100"
            maxLength={200}
            autoComplete="off"
            required
          />
        </div>
        {schedule.fields}
        {notify.fields}
        <p className="muted note">
          You hear of it once when it goes off, not at every check. It reads with your access to the tables.
        </p>
      </Form>
    </Dialog>
  );
}
