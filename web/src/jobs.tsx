import {
  ArrowDown,
  ArrowUp,
  CalendarClock,
  ChevronRight,
  Pause,
  Pencil,
  Play,
  Plus,
  Send as SendIcon,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, messageOf, type User } from "./api";
import { type Item, itemLink, useData } from "./data";
import { ItemIcon } from "./item-icon";
import { type Output, OutputView } from "./output";
import { type Notify, useNotify } from "./notify";
import { formatSeconds } from "./results";
import { type Send, SendFields, sendMode, sendName } from "./send";
import { DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";

export type Schedule =
  | { every: "minutes"; minutes: number }
  | { every: "hour"; minute: number }
  | { every: "day"; time: string }
  | { every: "week"; time: string; days: number[] }
  | { every: "month"; time: string; day: number };

type Status = "waiting" | "running" | "done" | "failed" | "stopped" | "skipped";

type Run = {
  id: string;
  scheduled: boolean;
  status: Status;
  error: string | null;
  created_at: string;
  seconds: number | null;
  git_commit?: string | null;
  rows_sent?: number | null;
};

export type Job = {
  id: number;
  name: string;
  schedule: Schedule | null;
  zone: string;
  paused: boolean;
  next_run_at: string | null;
  notify: Notify;
  from_git: boolean;
  steps: { item_id: number | null; name: string; kind: Item["kind"] | "send" | null; send: Send | null }[];
  last_run: Run | null;
};

type RunDetails = Run & {
  steps: {
    position: number;
    kind: Item["kind"] | "send";
    name: string;
    status: Status;
    error: string | null;
    seconds: number | null;
    /** Only for a table that was sent. It stays when the run no longer keeps what it showed. */
    rows_sent: number | null;
    cells: { type: "sql" | "python" | "rust" | "send"; source: string; status: Status; seconds: number; outputs: Output[] }[];
  }[];
};

const STATUS: Record<Status, string> = {
  waiting: "Waiting",
  running: "Running",
  done: "Done",
  failed: "Failed",
  stopped: "Stopped",
  skipped: "Skipped",
};
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const LANGUAGES = { sql: "SQL", python: "Python", rust: "Rust", send: "Send" };
const rowsSent = (count: number) => `${count.toLocaleString("en-US")} ${count === 1 ? "row" : "rows"} sent`;
const here = Intl.DateTimeFormat().resolvedOptions().timeZone;

const isActive = (run?: Run | null) => run?.status === "waiting" || run?.status === "running";
export const moment = (text: string) => new Date(text).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

export function describe({ schedule, zone }: Pick<Job, "schedule" | "zone">): string {
  if (!schedule) return "Only when you start it";
  const clock = zone === here ? "" : ` (${zone})`;
  if (schedule.every === "minutes") return `Every ${schedule.minutes} minutes`;
  if (schedule.every === "hour") return `Every hour at :${String(schedule.minute).padStart(2, "0")}${clock}`;
  const time = `at ${schedule.time.slice(0, 5)}${clock}`;
  if (schedule.every === "day") return `Every day ${time}`;
  if (schedule.every === "month") return `Every month on day ${schedule.day} ${time}`;
  const days = [...schedule.days].sort();
  if (days.join() === "0,1,2,3,4") return `Monday to Friday ${time}`;
  return `Every ${days.map((day) => DAYS[day]).join(", ")} ${time}`;
}

/** Like useData, and again every two seconds for as long as `active` says. */
export function useFresh<T>(path: string, active: (data: T) => boolean) {
  const loaded = useData<T>(path);
  const { data, reload } = loaded;
  const again = data !== undefined && active(data);
  useEffect(() => {
    if (!again) return;
    const timer = setInterval(reload, 2000);
    return () => clearInterval(timer);
  }, [again, reload]);
  return loaded;
}

function StatusTag({ run }: { run: Pick<Run, "status"> }) {
  return <span className={`tag status ${run.status}`}>{STATUS[run.status]}</span>;
}

export function JobsPage({ user }: { user: User }) {
  const { data: jobs, error } = useFresh<Job[]>("/jobs", (all) => all.some((job) => isActive(job.last_run)));
  const [creating, setCreating] = useState(false);
  const navigate = useNavigate();
  const newButton = user.role !== "viewer" && (
    <button className="primary" onClick={() => setCreating(true)}>
      <Plus size={18} /> New job
    </button>
  );
  return (
    <>
      {jobs?.length === 0 ? (
        <section className="empty">
          <CalendarClock size={36} />
          <h1>Jobs</h1>
          <p>
            {user.role === "viewer"
              ? "Only editors and admins can make jobs."
              : "Run your queries and notebooks by themselves, every hour, day, week or month."}
          </p>
          {newButton}
        </section>
      ) : (
        <>
          <div className="title-row">
            <h1>Jobs</h1>
            {newButton}
          </div>
          <ErrorText>{error}</ErrorText>
          {jobs && (
            <div className="card table data">
              <table>
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Runs</th>
                    <th>Last run</th>
                    <th>Next run</th>
                  </tr>
                </thead>
                <tbody>
                  {jobs.map((job) => (
                    <tr key={job.id}>
                      <td>
                        <Link to={`/jobs/${job.id}`}>{job.name}</Link>
                      </td>
                      <td>{describe(job)}</td>
                      <td>
                        {job.last_run ? (
                          <>
                            <StatusTag run={job.last_run} /> {moment(job.last_run.created_at)}
                          </>
                        ) : (
                          <span className="muted">Never</span>
                        )}
                      </td>
                      <td>{job.schedule && job.paused ? "Paused" : job.next_run_at && moment(job.next_run_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
      {creating && (
        <JobDialog
          onDone={(made) => {
            setCreating(false);
            if (made) navigate(`/jobs/${made.id}`);
          }}
        />
      )}
    </>
  );
}

export function JobPage({ user }: { user: User }) {
  const { id = "" } = useParams();
  const { data: job, error, reload } = useFresh<Job>(`/jobs/${id}`, (one) => isActive(one.last_run));
  const runs = useFresh<Run[]>(`/jobs/${id}/runs`, (all) => isActive(all[0]));
  const [dialog, setDialog] = useState<"edit" | "delete">();
  const [problem, setProblem] = useState("");
  const navigate = useNavigate();
  const canChange = user.role !== "viewer";
  const sends = job?.steps.some((step) => step.send) || runs.data?.some((run) => run.rows_sent != null);

  async function act(path: string, method: string, body?: unknown) {
    setProblem("");
    try {
      await api(`/jobs/${id}${path}`, method, body);
      reload();
      runs.reload();
    } catch (e) {
      setProblem(messageOf(e));
    }
  }

  if (!job) return <ErrorText>{error}</ErrorText>;
  const active = isActive(job.last_run) ? job.last_run : null;
  return (
    <>
      <nav className="path folder-path" aria-label="Path">
        <Link to="/jobs">Jobs</Link>
        <span aria-current="page">
          <ChevronRight size={14} />
          {job.name}
        </span>
      </nav>
      <div className="title-row">
        <h1>{job.name}</h1>
        <div className="buttons">
          <button className="icon" title="Delete" aria-label="Delete job" onClick={() => setDialog("delete")}>
            <Trash2 size={18} />
          </button>
          {canChange && (
            <button onClick={() => setDialog("edit")}>
              <Pencil size={18} /> Edit
            </button>
          )}
          {job.schedule && (
            <button onClick={() => act("/paused", "PUT", { paused: !job.paused })}>
              {job.paused ? <CalendarClock size={18} /> : <Pause size={18} />}
              {job.paused ? "Resume schedule" : "Pause schedule"}
            </button>
          )}
          {active ? (
            <button className="primary" onClick={() => act(`/runs/${active.id}/stop`, "POST")}>
              <Square size={16} fill="currentColor" /> Stop
            </button>
          ) : (
            canChange && (
              <button className="primary" onClick={() => act("/runs", "POST")}>
                <Play size={16} fill="currentColor" /> Run now
              </button>
            )
          )}
        </div>
      </div>
      <ErrorText>{problem || error}</ErrorText>
      <p className="muted">
        {describe(job)}. {job.from_git && "It runs the newest version from Git. "}
        {job.schedule && (job.paused ? "The schedule is paused." : `Next run: ${moment(job.next_run_at!)}.`)}
      </p>

      <h2 className="section">Steps</h2>
      <ol className="card list">
        {job.steps.map((step, i) => (
          <li key={i}>
            <span className="muted">{i + 1}</span>
            <ItemIcon kind={step.kind} />
            {step.send ? (
              <span>
                Send {sendName(step.send)} <span className="muted">{sendMode(step.send)}</span>
                {!step.send.connection && <span className="error"> Edit the job and choose another connection.</span>}
              </span>
            ) : step.item_id && step.kind && step.kind !== "send" ? (
              <Link to={itemLink({ id: step.item_id, kind: step.kind })}>{step.name}</Link>
            ) : (
              <span className="error">{step.name} was deleted</span>
            )}
          </li>
        ))}
      </ol>

      <h2 className="section">Runs</h2>
      <ErrorText>{runs.error}</ErrorText>
      {runs.data?.length === 0 && <p className="muted">This job has not run yet.</p>}
      {runs.data && runs.data.length > 0 && (
        <div className="card table data">
          <table>
            <thead>
              <tr>
                <th>Started</th>
                <th>Result</th>
                <th className="number">Time</th>
                {sends && <th className="number">Rows sent</th>}
                <th>By</th>
                <th>Error</th>
              </tr>
            </thead>
            <tbody>
              {runs.data.map((run) => (
                <tr key={run.id}>
                  <td>
                    {run.status === "skipped" ? (
                      moment(run.created_at)
                    ) : (
                      <Link to={`/jobs/${id}/runs/${run.id}`}>{moment(run.created_at)}</Link>
                    )}
                  </td>
                  <td>
                    <StatusTag run={run} />
                  </td>
                  <td className="number">{run.seconds === null ? "" : formatSeconds(run.seconds)}</td>
                  {sends && <td className="number">{run.rows_sent?.toLocaleString("en-US")}</td>}
                  <td>{run.scheduled ? "Schedule" : "You"}</td>
                  <td className="run-error">{run.error?.split("\n").filter(Boolean).at(-1)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {dialog === "edit" && (
        <JobDialog
          job={job}
          onDone={() => {
            setDialog(undefined);
            reload();
          }}
        />
      )}
      {dialog === "delete" && (
        <DeleteDialog
          what={job.name}
          path={`/jobs/${id}`}
          onDone={(deleted) => {
            setDialog(undefined);
            if (deleted) navigate("/jobs");
          }}
        />
      )}
    </>
  );
}

export function JobRunPage() {
  const { id = "", run: runId = "" } = useParams();
  const job = useData<Job>(`/jobs/${id}`);
  const { data: run, error, reload } = useFresh<RunDetails>(`/jobs/${id}/runs/${runId}`, isActive);
  const [problem, setProblem] = useState("");
  if (!run || !job.data) return <ErrorText>{error || job.error}</ErrorText>;
  const nothingKept = !isActive(run) && run.status === "done" && run.steps.every((step) => step.cells.length === 0 && step.rows_sent === null);
  return (
    <>
      <nav className="path folder-path" aria-label="Path">
        <Link to="/jobs">Jobs</Link>
        <span>
          <ChevronRight size={14} />
          <Link to={`/jobs/${id}`}>{job.data.name}</Link>
        </span>
        <span aria-current="page">
          <ChevronRight size={14} />
          {moment(run.created_at)}
        </span>
      </nav>
      <div className="title-row">
        <div className="sql-name">
          <h1>{moment(run.created_at)}</h1>
          <StatusTag run={run} />
          <span className="muted">
            {run.scheduled ? "Started by the schedule" : "Started by you"}
            {run.seconds !== null && `, took ${formatSeconds(run.seconds)}`}
            {run.git_commit && `, from Git: ${run.git_commit}`}
          </span>
        </div>
        {isActive(run) && (
          <button
            className="primary"
            onClick={() =>
              api(`/jobs/${id}/runs/${runId}/stop`, "POST").then(reload, (e) => setProblem(messageOf(e)))
            }
          >
            <Square size={16} fill="currentColor" /> Stop
          </button>
        )}
      </div>
      <ErrorText>{problem || error}</ErrorText>
      {run.error && run.steps.every((step) => !step.error) && <ErrorText>{run.error}</ErrorText>}
      {nothingKept && <p className="muted">Only the last 20 runs keep what they showed.</p>}
      {run.steps.map((step) => (
        <section key={step.position} className="run-step" aria-label={step.name}>
          <h2>
            <ItemIcon kind={step.kind} /> {step.name}{" "}
            <StatusTag run={step} />
            {step.seconds !== null && <small className="muted">{formatSeconds(step.seconds)}</small>}
            {step.rows_sent !== null && <small className="muted">{rowsSent(step.rows_sent)}</small>}
          </h2>
          {step.error && !step.cells.some((cell) => cell.outputs.some((output) => output.type === "error")) && (
            <ErrorText>{step.error}</ErrorText>
          )}
          {step.cells.map((cell, i) => (
            <div key={i} className="card run-cell">
              <details open={cell.status === "failed"}>
                <summary>
                  <ChevronRight size={14} /> {LANGUAGES[cell.type]}
                  <span className="muted">{cell.source.replace(/\s+/g, " ").slice(0, 120)}</span>
                </summary>
                <pre>{cell.source}</pre>
              </details>
              {cell.outputs.map((output, n) => (
                <OutputView
                  key={n}
                  output={output}
                  name={step.name}
                  folded={cell.outputs.some((one) => one.type === "blocked")}
                />
              ))}
            </div>
          ))}
        </section>
      ))}
    </>
  );
}

/** The fields of a schedule, and what someone filled in there. */
export function useSchedule(job?: Pick<Job, "schedule" | "zone">, always = false, label = always ? "Checks" : "Runs") {
  const was = job?.schedule;
  const [every, setEvery] = useState<Schedule["every"] | "">(job ? (was?.every ?? "") : "day");
  const [days, setDays] = useState(was?.every === "week" ? was.days : [0, 1, 2, 3, 4]);
  const zone = job?.zone ?? here;

  function read(values: Record<string, string>) {
    if (every === "week" && days.length === 0) throw new Error("Choose at least one day.");
    const schedule = {
      "": null,
      minutes: { every, minutes: Number(values.minutes) },
      hour: { every, minute: Number(values.minute) },
      day: { every, time: values.time },
      week: { every, time: values.time, days },
      month: { every, time: values.time, day: Number(values.day) },
    }[every];
    return { schedule, zone };
  }

  const fields = (
    <>
      <label className="field">
        <b>{label}</b>
        <select value={every} onChange={(e) => setEvery(e.target.value as typeof every)}>
          {!always && <option value="">Only when I start it</option>}
          <option value="minutes">Every few minutes</option>
          <option value="hour">Every hour</option>
          <option value="day">Every day</option>
          <option value="week">Every week</option>
          <option value="month">Every month</option>
        </select>
      </label>
      {every === "week" && (
        <div className="days" role="group" aria-label="Days">
          {DAYS.map((name, day) => (
            <label key={name} className="choice">
              <input
                type="checkbox"
                checked={days.includes(day)}
                onChange={(e) => setDays(e.target.checked ? [...days, day] : days.filter((d) => d !== day))}
              />
              {name.slice(0, 3)}
            </label>
          ))}
        </div>
      )}
      {every === "month" && (
        <Field
          label="Day of the month"
          name="day"
          type="number"
          min={1}
          max={31}
          defaultValue={was?.every === "month" ? was.day : 1}
          hint="In a shorter month it runs on the last day."
          required
        />
      )}
      {every === "hour" && (
        <Field
          label="Minutes past the hour"
          name="minute"
          type="number"
          min={0}
          max={59}
          defaultValue={was?.every === "hour" ? was.minute : 0}
          required
        />
      )}
      {every === "minutes" && (
        <label className="field">
          <b>Minutes</b>
          <select name="minutes" defaultValue={was?.every === "minutes" ? was.minutes : 15}>
            {[5, 10, 15, 30].map((minutes) => (
              <option key={minutes} value={minutes}>
                Every {minutes} minutes
              </option>
            ))}
          </select>
        </label>
      )}
      {every !== "" && every !== "hour" && every !== "minutes" && (
        <Field
          label="Time"
          name="time"
          type="time"
          defaultValue={was && "time" in was ? was.time.slice(0, 5) : "07:00"}
          hint={zone.replaceAll("_", " ")}
          required
        />
      )}
    </>
  );
  return { fields, read };
}

function JobDialog({ job, onDone }: { job?: Job; onDone: (saved?: Job) => void }) {
  const items = useData<Item[]>("/items");
  const git = useData<unknown[]>("/git");
  const [fromGit, setFromGit] = useState(job?.from_git ?? false);
  const [steps, setSteps] = useState<(number | Send)[]>(job?.steps.flatMap((step) => step.send ?? step.item_id ?? []) ?? []);
  /** The place of the step to send a table that is open now. After the last one for a new step. */
  const [sending, setSending] = useState<number>();
  const schedule = useSchedule(job);
  const notify = useNotify(job?.notify, "When it fails", "Also tell me when it is done");
  const move = (at: number, by: 1 | -1) => setSteps(steps.toSpliced(at, 1).toSpliced(at + by, 0, steps[at]));

  return (
    <Dialog title={job ? "Edit job" : "New job"} onClose={() => onDone()}>
      <Form
        submit={job ? "Save" : "Create"}
        onCancel={() => onDone()}
        action={async (values) => {
          if (sending !== undefined) throw new Error("Finish or cancel the step that sends a table first.");
          if (steps.length === 0) throw new Error("Add at least one step.");
          const body = { name: values.name, steps, ...schedule.read(values), paused: job?.paused ?? false, notify: notify.value, from_git: fromGit };
          onDone(await (job ? api<Job>(`/jobs/${job.id}`, "PUT", body) : api<Job>("/jobs", "POST", body)));
        }}
      >
        <Field label="Name" name="name" defaultValue={job?.name} maxLength={200} autoComplete="off" autoFocus required />
        <div className="field">
          <b id="job-steps">Steps, one after another</b>
          {steps.length > 0 && (
            <ol className="card list steps" aria-labelledby="job-steps">
              {steps.map((step, i) => {
                const name =
                  typeof step === "number"
                    ? (items.data?.find((item) => item.id === step)?.name ?? "")
                    : `Send ${sendName(step)}`;
                return (
                  <li key={i}>
                    <span className="grow">{name}</span>
                    {typeof step !== "number" && (
                      <button type="button" className="icon" aria-label={`Change ${name}`} onClick={() => setSending(i)}>
                        <Pencil size={16} />
                      </button>
                    )}
                    <button type="button" className="icon" aria-label={`Move ${name} up`} disabled={i === 0 || sending !== undefined} onClick={() => move(i, -1)}>
                      <ArrowUp size={16} />
                    </button>
                    <button
                      type="button"
                      className="icon"
                      aria-label={`Move ${name} down`}
                      disabled={i === steps.length - 1 || sending !== undefined}
                      onClick={() => move(i, 1)}
                    >
                      <ArrowDown size={16} />
                    </button>
                    <button type="button" className="icon" aria-label={`Remove ${name}`} disabled={sending !== undefined} onClick={() => setSteps(steps.toSpliced(i, 1))}>
                      <X size={16} />
                    </button>
                  </li>
                );
              })}
            </ol>
          )}
          <select
            aria-label="Add a step"
            value=""
            onChange={(e) => e.target.value && setSteps([...steps, Number(e.target.value)])}
          >
            <option value="">{items.data?.length === 0 ? "Save a query or notebook first" : "Add a step…"}</option>
            {(["notebook", "query"] as const).map((kind) => (
              <optgroup key={kind} label={kind === "notebook" ? "Notebooks" : "Queries"}>
                {items.data
                  ?.filter((item) => item.kind === kind)
                  .map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
              </optgroup>
            ))}
          </select>
          {sending === undefined ? (
            <button type="button" className="add-send" onClick={() => setSending(steps.length)}>
              <SendIcon size={16} /> Send a table to Postgres
            </button>
          ) : (
            <SendFields
              key={sending}
              send={steps[sending] as Send | undefined}
              onDone={(send) => {
                if (send) setSteps(steps.toSpliced(sending, 1, send));
                setSending(undefined);
              }}
            />
          )}
        </div>
        {(fromGit || (git.data?.length ?? 0) > 0) && (
          <label className="choice">
            <input type="checkbox" checked={fromGit} onChange={(e) => setFromGit(e.target.checked)} />
            <span>
              Run the newest version from Git
              <small className="muted">
                The queries and notebooks must be in a Git folder. Changes that are not committed do not run. Everyone who can push to
                the branch can change what runs with your access.
              </small>
            </span>
          </label>
        )}
        {schedule.fields}
        {notify.fields}
        <p className="muted note">A job runs with your access to the tables. Only you see its results.</p>
      </Form>
    </Dialog>
  );
}
