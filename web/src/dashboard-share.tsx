import { Mail } from "lucide-react";
import { useState } from "react";
import { AccessDialog, type Person } from "./access";
import { api, messageOf, type User } from "./api";
import { type SavedItem, useData } from "./data";
import { describe, moment, type Schedule, useSchedule } from "./jobs";
import { Dialog, ErrorText, Form } from "./ui";

type Sharing = {
  /** People see it with the owner's access to tables. */
  on: boolean;
  owner: string;
  /** What somebody else changed since the owner approved the SQL. */
  waiting: string[];
};

/** Who can open the dashboard, and with whose access they see its numbers. */
export function ShareDashboard({ item, onDone }: { item: SavedItem; onDone: () => void }) {
  const { data } = useData<Sharing>(`/dashboards/${item.id}/sharing`);
  const [chosen, setChosen] = useState<boolean>();
  const on = chosen ?? data?.on ?? false;
  const waiting = data?.on ? data.waiting : [];
  return (
    <AccessDialog
      name={item.name}
      path={`/items/${item.id}/access`}
      note={() => "Sharing gives people the dashboard. What they see in it depends on the choice below."}
      extra={
        data && (
          <fieldset>
            <legend>They see its numbers with</legend>
            <label className="choice">
              <input type="radio" name="whose" checked={!on} onChange={() => setChosen(false)} />
              <span>
                Their own access to the tables
                <small className="muted">Without access to a table, they see a message in place of the numbers.</small>
              </span>
            </label>
            <label className="choice">
              <input type="radio" name="whose" checked={on} onChange={() => setChosen(true)} />
              <span>
                My access to the tables
                <small className="muted">
                  Everyone who can open the dashboard sees all that its queries and filters show, also when they can't
                  open the tables. They can't run other SQL with your access.
                </small>
              </span>
            </label>
            {on && waiting.length > 0 && (
              <p className="error" role="note">
                Someone else changed {waiting.join(", ")}. These don't use your access yet. Look at their SQL first:
                saving here approves it.
              </p>
            )}
          </fieldset>
        )
      }
      alsoSave={async () => {
        if (data && (on !== data.on || (on && waiting.length > 0)))
          await api(`/dashboards/${item.id}/sharing`, "PUT", { on, version: item.version });
      }}
      onDone={onDone}
    />
  );
}

type Plan = {
  schedule: Schedule;
  zone: string;
  paused: boolean;
  next_run_at: string | null;
  sent_at: string | null;
  problem: string | null;
  people: number[];
};
type MailState = { mail: boolean; gets_it: boolean; plan: Plan | null };

export function MailButton({ item, user }: { item: SavedItem; user: User }) {
  const { data, reload } = useData<MailState>(`/dashboards/${item.id}/mail`);
  const [open, setOpen] = useState(false);
  const manage = item.access === "manage" && user.role !== "viewer";
  if (!data || (!manage && !data.gets_it && !data.mail)) return null;
  const close = () => {
    setOpen(false);
    reload();
  };
  return (
    <>
      <button onClick={() => setOpen(true)}>
        <Mail size={18} /> Email
      </button>
      {open && !data.mail && (
        <Dialog title="Email this dashboard" onClose={close}>
          <p>
            LakeDojo can't send email yet. An admin sets that up under Email and channels, with the address of a mail
            server.
          </p>
          <div className="actions">
            <button onClick={close}>Close</button>
          </div>
        </Dialog>
      )}
      {open && data.mail && manage && <PlanDialog item={item} user={user} plan={data.plan} onDone={close} />}
      {open && data.mail && !manage && <MyMail item={item} gets={data.gets_it} onDone={close} />}
    </>
  );
}

const here = Intl.DateTimeFormat().resolvedOptions().timeZone;

/** Sends one email to the person at the page, to see how it looks. */
function SendMe({ item }: { item: SavedItem }) {
  const [state, setState] = useState<"" | "busy" | "sent">("");
  const [error, setError] = useState("");
  return (
    <div className="mail-now">
      <button
        type="button"
        disabled={state === "busy"}
        onClick={async () => {
          setState("busy");
          setError("");
          try {
            await api(`/dashboards/${item.id}/mail/me`, "POST", { zone: here });
            setState("sent");
          } catch (e) {
            setState("");
            setError(messageOf(e));
          }
        }}
      >
        {state === "busy" ? "Sending…" : "Send me one now"}
      </button>
      {state === "sent" && <span role="status"> Sent. Look in your mailbox.</span>}
      <ErrorText>{error}</ErrorText>
    </div>
  );
}

function MyMail({ item, gets, onDone }: { item: SavedItem; gets: boolean; onDone: () => void }) {
  const [error, setError] = useState("");
  return (
    <Dialog title="Email this dashboard" onClose={onDone}>
      <p>{gets ? `${item.owner} sends you this dashboard by email.` : "Only its owner can send it on a schedule."}</p>
      <SendMe item={item} />
      <ErrorText>{error}</ErrorText>
      <div className="actions">
        {gets && (
          <button
            onClick={() =>
              api(`/dashboards/${item.id}/mail/me`, "DELETE").then(onDone, (e) => setError(messageOf(e)))
            }
          >
            Stop this email
          </button>
        )}
        <button onClick={onDone}>Close</button>
      </div>
    </Dialog>
  );
}

function PlanDialog({
  item,
  user,
  plan,
  onDone,
}: {
  item: SavedItem;
  user: User;
  plan: Plan | null;
  onDone: () => void;
}) {
  const everyone = useData<Person[]>("/people");
  const [people, setPeople] = useState(plan?.people ?? [user.id]);
  const [paused, setPaused] = useState(plan?.paused ?? false);
  const schedule = useSchedule(plan ?? undefined, true, "Send it");
  const [error, setError] = useState("");
  const others = (everyone.data ?? []).filter((person) => !people.includes(person.id));
  const nameOf = (id: number) => everyone.data?.find((person) => person.id === id)?.name ?? "";
  return (
    <Dialog title="Email this dashboard" onClose={onDone}>
      {plan && (
        <p className="muted mail-now">
          {plan.next_run_at ? `Goes out ${describe(plan).toLowerCase()}. Next: ${moment(plan.next_run_at)}.` : "Paused."}
          {plan.sent_at && ` Last sent: ${moment(plan.sent_at)}.`}
        </p>
      )}
      <ErrorText>{plan?.problem || error}</ErrorText>
      <Form
        submit={plan ? "Save" : "Start sending"}
        onCancel={onDone}
        action={async (values) => {
          if (people.length === 0) throw new Error("Choose at least one person.");
          await api(`/dashboards/${item.id}/mail`, "PUT", { ...schedule.read(values), people, paused });
          onDone();
        }}
      >
        <div className="field">
          <b>To</b>
          {people.map((id) => (
            <div key={id} className="person">
              <span className="grow">{nameOf(id)}</span>
              <button type="button" className="link" onClick={() => setPeople(people.filter((one) => one !== id))}>
                Remove
              </button>
            </div>
          ))}
          {others.length > 0 && (
            <select
              aria-label="Add a person"
              value=""
              onChange={(e) => e.target.value && setPeople([...people, Number(e.target.value)])}
            >
              <option value="">Add a person…</option>
              {others.map((person) => (
                <option key={person.id} value={person.id}>
                  {person.name} ({person.email})
                </option>
              ))}
            </select>
          )}
        </div>
        {schedule.fields}
        {plan && (
          <label className="choice">
            <input type="checkbox" checked={paused} onChange={(e) => setPaused(e.target.checked)} />
            <span>Pause it</span>
          </label>
        )}
        <p className="muted note">
          The numbers are in the email itself. Each person gets what they would see on the page. Charts come as tables
          with bars.
        </p>
      </Form>
      <SendMe item={item} />
      {plan && (
        <button
          className="link"
          onClick={() => api(`/dashboards/${item.id}/mail`, "DELETE").then(onDone, (e) => setError(messageOf(e)))}
        >
          Stop sending it
        </button>
      )}
    </Dialog>
  );
}
