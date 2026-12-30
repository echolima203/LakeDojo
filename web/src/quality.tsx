import { Check, ChevronRight, Pencil, Play, Plus, Square, SquareTerminal, ThumbsDown, ThumbsUp, Trash2, X } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, messageOf } from "./api";
import { useData } from "./data";
import { moment, useFresh } from "./jobs";
import { DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";

export type Rating = { good: boolean; note: string; shared: boolean };

type Example = {
  id: number;
  question: string;
  sql: string;
  reads: string[][];
  updated_by: string | null;
  updated_at: string;
};

type Test = {
  id: number;
  person: string | null;
  model: string;
  share_values: boolean;
  started_at: string;
  status: "running" | "done" | "stopped" | "failed";
  error: string | null;
  good: number;
  questions: number;
  cost: number | null;
  results: { question: string; right: boolean; seconds: number; answer: string; code: string; problem: string | null }[];
};

type Ratings = {
  days: number;
  counts: { model: string; good: number; wrong: number }[];
  shown: { id: number; question: string; sql: string; good: boolean; note: string; rated_at: string; person: string }[];
};

type Status = { ready: boolean; model: string; sent_to: string; share_values: boolean };

/** Correct or not, under an answer. */
export function RateAnswer({
  question,
  text,
  sql,
  saved,
  approves,
}: {
  question: number;
  text: string;
  /** The last query of the answer that worked. */
  sql?: string;
  saved?: Rating | null;
  /** This person can approve examples. */
  approves: boolean;
}) {
  const [rating, setRating] = useState(saved ?? undefined);
  const [error, setError] = useState("");
  const [dialog, setDialog] = useState<"show" | "example">();
  const [added, setAdded] = useState(false);
  const path = `/shifu/questions/${question}/rating`;

  async function save(now?: Rating) {
    await (now ? api(path, "PUT", now) : api(path, "DELETE"));
    setRating(now);
  }
  const press = (good: boolean) => {
    setError("");
    const now = rating?.good === good ? undefined : { good, note: "", shared: false };
    save(now).catch((e) => setError(messageOf(e)));
  };
  return (
    <div className="rate">
      <button className="small" aria-pressed={rating?.good === true} onClick={() => press(true)}>
        <ThumbsUp size={15} /> Correct
      </button>
      <button className="small" aria-pressed={rating?.good === false} onClick={() => press(false)}>
        <ThumbsDown size={15} /> Not correct
      </button>
      {rating && (
        <button className="link" onClick={() => setDialog("show")}>
          {rating.shared ? "Shown to the admins" : "Show it to the admins"}
        </button>
      )}
      {approves && rating?.good && sql && !added && (
        <button className="link" onClick={() => setDialog("example")}>
          Save as approved example
        </button>
      )}
      {added && <span className="muted">Saved as an example</span>}
      <ErrorText>{error}</ErrorText>
      {dialog === "show" && rating && (
        <Dialog title="Show this answer to the admins" onClose={() => setDialog(undefined)}>
          <Form
            submit={rating.shared ? "Save" : "Show it"}
            onCancel={() => setDialog(undefined)}
            action={async ({ note }) => {
              await save({ ...rating, note, shared: true });
              setDialog(undefined);
            }}
          >
            <p>
              They see your name, this question, the last SQL of the answer and your note. They don't see the rest of the
              chat or the result.
            </p>
            <Field
              label="Note (optional)"
              name="note"
              defaultValue={rating.note}
              placeholder={rating.good ? "" : "Returned orders should not count"}
              maxLength={1000}
              autoComplete="off"
            />
            {rating.shared && (
              <button
                type="button"
                className="link"
                onClick={() =>
                  save({ ...rating, note: "", shared: false }).then(
                    () => setDialog(undefined),
                    (e) => setError(messageOf(e)),
                  )
                }
              >
                Don't show it any more
              </button>
            )}
          </Form>
        </Dialog>
      )}
      {dialog === "example" && (
        <ExampleDialog
          start={{ question: text, sql: sql! }}
          onDone={(saved) => {
            setDialog(undefined);
            setAdded(saved);
          }}
        />
      )}
    </div>
  );
}

function ExampleDialog({
  example,
  start,
  onDone,
}: {
  example?: Example;
  start?: { question: string; sql: string };
  onDone: (changed: boolean) => void;
}) {
  const { question, sql } = example ?? start ?? {};
  return (
    <Dialog title={example ? "Edit example" : "New approved example"} onClose={() => onDone(false)}>
      <Form
        submit="Save"
        onCancel={() => onDone(false)}
        action={async (body) => {
          await (example ? api(`/shifu/examples/${example.id}`, "PUT", body) : api("/shifu/examples", "POST", body));
          onDone(true);
        }}
      >
        <p>
          Shifu gets this with questions that look like it, from everyone who can read its tables. So leave out what
          others should not see, such as a name in the question or in the SQL.
        </p>
        <Field
          label="Question"
          name="question"
          defaultValue={question?.slice(0, 500)}
          placeholder="What was the revenue per country last month?"
          maxLength={500}
          autoComplete="off"
          required
        />
        <div className="field">
          <label htmlFor="example-sql">SQL that answers it</label>
          <textarea
            id="example-sql"
            name="sql"
            className="sql-text"
            rows={9}
            maxLength={5000}
            spellCheck={false}
            defaultValue={sql}
            aria-describedby="example-sql-hint"
            required
          />
          <small id="example-sql-hint" className="muted">
            LakeDojo runs it once when you save.
          </small>
        </div>
      </Form>
    </Dialog>
  );
}

/** For admins: how good the answers are, and what makes them better. */
export function QualityPage() {
  const [added, setAdded] = useState(0);
  return (
    <>
      <p className="path">
        <Link to="/shifu">Shifu</Link>
      </p>
      <h1>Quality of the answers</h1>
      <Tests />
      <Answers onExample={() => setAdded(added + 1)} />
      <Examples key={added} />
    </>
  );
}

const money = (cost: number) => (cost < 0.01 ? "less than $0.01" : `about $${cost.toFixed(2)}`);

function Tests() {
  const status = useData<Status>("/shifu/status").data;
  const { data: tests, error, reload } = useFresh<Test[]>("/shifu/tests", (all) => all[0]?.status === "running");
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState("");
  const running = tests?.[0]?.status === "running";
  return (
    <section className="quality">
      <div className="title-row">
        <h2>Test with 20 questions</h2>
        {running ? (
          <button onClick={() => api("/shifu/tests/stop", "POST").then(reload, (e) => setProblem(messageOf(e)))}>
            <Square size={16} /> Stop
          </button>
        ) : (
          <button className="primary" disabled={!status?.ready} onClick={() => setAsking(true)}>
            <Play size={16} /> Start the test
          </button>
        )}
      </div>
      <p className="muted">
        Shifu gets 20 questions about made-up tables, and LakeDojo checks each answer. Do this after you choose another
        model.
        {status && !status.ready && " Set up Shifu first."}
      </p>
      <ErrorText>{error ?? problem}</ErrorText>
      {tests?.map((test, i) => <TestResult key={test.id} test={test} open={i === 0} />)}
      {asking && status && (
        <Dialog title="Start the test" onClose={() => setAsking(false)}>
          <Form
            submit="Start"
            onCancel={() => setAsking(false)}
            action={async () => {
              await api("/shifu/tests", "POST");
              setProblem("");
              setAsking(false);
              reload();
            }}
          >
            <p>
              <strong>{status.model}</strong> ({status.sent_to}) gets 20 questions with your key, so the service can bill
              them as usual. This takes a few minutes. Until it is done, you can't ask Shifu something else yourself.
            </p>
            <p>
              LakeDojo makes the tables in a new schema called shifu_test, which only you can open, and deletes it at the
              end. The data is made up. Shifu's instructions, skills and memories count here too, as in your own chats.
            </p>
          </Form>
        </Dialog>
      )}
    </section>
  );
}

function TestResult({ test, open }: { test: Test; open: boolean }) {
  const asked = test.results.length;
  const state = {
    running: `Question ${Math.min(asked + 1, test.questions)} of ${test.questions}…`,
    done: `${test.good} of ${test.questions} correct`,
    stopped: `Stopped. ${test.good} of ${asked} correct`,
    failed: "Failed",
  }[test.status];
  return (
    <details className="card test" open={open}>
      <summary>
        <ChevronRight size={16} />
        <strong role={test.status === "running" ? "status" : undefined}>{state}</strong>
        <span>{test.model}</span>
        <span className="muted">
          {moment(test.started_at)}
          {test.cost !== null && ` · ${money(test.cost)}`}
          {!test.share_values && " · without values from tables"}
        </span>
      </summary>
      <ErrorText>{test.error}</ErrorText>
      <ol>
        {test.results.map((one, i) => (
          <li key={i}>
            <details>
              <summary>
                {one.right ? (
                  <Check size={16} className="right" aria-label="Correct" />
                ) : (
                  <X size={16} className="wrong" aria-label="Not correct" />
                )}
                <span>{one.question}</span>
                <small className="muted">{one.seconds.toFixed(1)} s</small>
              </summary>
              {one.code && <pre className="kept">{one.code}</pre>}
              {one.answer && <p className="said">{one.answer}</p>}
              {one.problem && <p className="muted">{one.problem}</p>}
            </details>
          </li>
        ))}
      </ol>
    </details>
  );
}

function Answers({ onExample }: { onExample: () => void }) {
  const { data, error } = useData<Ratings>("/shifu/ratings");
  const [example, setExample] = useState<{ question: string; sql: string }>();
  const navigate = useNavigate();
  return (
    <section className="quality">
      <h2>What people say</h2>
      <p className="muted">
        Under each answer people can say if it was correct. Chats are private, so you see only the numbers, and the
        answers that someone chose to show.
      </p>
      <ErrorText>{error}</ErrorText>
      {data && data.counts.length === 0 && <p>Nobody has done that in the last {data.days} days.</p>}
      {data && data.counts.length > 0 && (
        <div className="card">
          <table>
            <thead>
              <tr>
                <th>Model, last {data.days} days</th>
                <th>Correct</th>
                <th>Not correct</th>
              </tr>
            </thead>
            <tbody>
              {data.counts.map((one) => (
                <tr key={one.model}>
                  <td>{one.model || "Unknown"}</td>
                  <td>{one.good.toLocaleString()}</td>
                  <td>{one.wrong.toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data?.shown.map((one) => (
        <section key={one.id} className="card pad metric">
          <div className="title-row">
            <h3>{one.question}</h3>
            {one.sql && (
              <div className="buttons">
                <button onClick={() => setExample(one)}>Save as example</button>
                <button
                  className="icon"
                  title="Open in the SQL editor"
                  aria-label={`Open the SQL of ${one.question} in the SQL editor`}
                  onClick={() => navigate("/sql", { state: { text: one.sql } })}
                >
                  <SquareTerminal size={16} />
                </button>
              </div>
            )}
          </div>
          {one.note && <p>{one.note}</p>}
          {one.sql && <pre className="kept">{one.sql}</pre>}
          <small className="muted">
            {one.good ? "Correct" : "Not correct"}, says {one.person} · {moment(one.rated_at)}
          </small>
        </section>
      ))}
      {example && (
        <ExampleDialog
          start={example}
          onDone={(saved) => {
            setExample(undefined);
            if (saved) onExample();
          }}
        />
      )}
    </section>
  );
}

function Examples() {
  const { data, error, reload } = useData<Example[]>("/shifu/examples");
  const [dialog, setDialog] = useState<{ edit?: Example } | { delete: Example }>();
  const close = (changed: boolean) => {
    setDialog(undefined);
    if (changed) reload();
  };
  return (
    <section className="quality">
      <div className="title-row">
        <h2>Approved examples</h2>
        <button onClick={() => setDialog({})}>
          <Plus size={18} /> New example
        </button>
      </div>
      <p className="muted">
        Questions with SQL that you checked. Shifu builds on them when a question is alike. You can also save an answer in
        a chat as an example, after you press "Correct".
      </p>
      <ErrorText>{error}</ErrorText>
      {data?.length === 0 && <p>There are none yet.</p>}
      {data?.map((one) => (
        <section key={one.id} className="card pad metric">
          <div className="title-row">
            <h3>{one.question}</h3>
            <div className="buttons">
              <button className="icon" title="Edit" aria-label={`Edit ${one.question}`} onClick={() => setDialog({ edit: one })}>
                <Pencil size={16} />
              </button>
              <button
                className="icon"
                title="Delete"
                aria-label={`Delete ${one.question}`}
                onClick={() => setDialog({ delete: one })}
              >
                <Trash2 size={16} />
              </button>
            </div>
          </div>
          <pre className="kept">{one.sql}</pre>
          <small className="muted">
            Changed {moment(one.updated_at)}
            {one.updated_by && ` by ${one.updated_by}`}
          </small>
        </section>
      ))}
      {dialog &&
        ("delete" in dialog ? (
          <DeleteDialog what="this example" path={`/shifu/examples/${dialog.delete.id}`} onDone={close} />
        ) : (
          <ExampleDialog example={dialog.edit} onDone={close} />
        ))}
    </section>
  );
}
