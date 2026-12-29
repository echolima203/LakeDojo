import { Bell } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { api, switchWorkspace, workspaceNow } from "./api";
import { useData } from "./data";
import { moment } from "./jobs";
import { ErrorText } from "./ui";

/** Who hears of a job or an alert. The person's own list always has it. */
export type Notify = { mail: boolean; channels: number[]; good: boolean };

export type Channel = { id: number; name: string; kind: "slack" | "teams" | "other" };

type Notice = {
  id: number;
  title: string;
  text: string;
  path: string;
  good: boolean;
  created_at: string;
  seen: boolean;
  workspace_id: number | null;
  workspace: string | null;
};

const LOOK_AGAIN = 30_000;
const CHANGED = "lakedojo-notices-seen";

/** How many notifications the person has not seen. */
export function useNew(pathname: string): number {
  const [count, setCount] = useState(0);
  useEffect(() => {
    const look = () =>
      api<{ new: number }>("/notices/new").then(
        (found) => setCount(found.new),
        () => {},
      );
    look();
    const timer = setInterval(() => document.visibilityState === "visible" && look(), LOOK_AGAIN);
    window.addEventListener(CHANGED, look);
    return () => {
      clearInterval(timer);
      window.removeEventListener(CHANGED, look);
    };
  }, [pathname]);
  return count;
}

export function NotificationsPage() {
  const { data, error } = useData<Notice[]>("/notices");
  useEffect(() => {
    if (!data?.some((notice) => !notice.seen)) return;
    api("/notices/seen", "POST", { up_to: data[0].id }).then(
      () => window.dispatchEvent(new Event(CHANGED)),
      () => {},
    );
  }, [data]);
  if (data?.length === 0)
    return (
      <section className="empty">
        <Bell size={36} />
        <h1>Notifications</h1>
        <p>You see it here when one of your jobs fails, or when an alert goes off.</p>
      </section>
    );
  return (
    <>
      <div className="title-row">
        <h1>Notifications</h1>
      </div>
      <ErrorText>{error}</ErrorText>
      {data && (
        <ul className="card list notices">
          {data.map((notice) => (
            <li key={notice.id} className={notice.seen ? undefined : "unseen"}>
              {notice.workspace_id && notice.workspace_id !== workspaceNow() ? (
                <a
                  href={notice.path}
                  onClick={(event) => {
                    event.preventDefault();
                    switchWorkspace(notice.workspace_id!, notice.path);
                  }}
                >
                  {notice.title}
                </a>
              ) : (
                <Link to={notice.path}>{notice.title}</Link>
              )}
              {notice.text && <p>{notice.text.length > 500 ? `${notice.text.slice(0, 500)}…` : notice.text}</p>}
              <small className="muted">
                {moment(notice.created_at)}
                {notice.workspace && notice.workspace_id !== workspaceNow() && `, in ${notice.workspace}`}
                {!notice.seen && ", new"}
              </small>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** The fields that say who hears of it. */
export function useNotify(was: Notify | undefined, title: string, good: string) {
  const { data } = useData<{ mail: boolean; channels: Channel[] }>("/notifications/choices");
  const [value, setValue] = useState<Notify>(was ?? { mail: true, channels: [], good: false });
  const known = data
    ? value.channels.filter((id) => data.channels.some((channel) => channel.id === id))
    : value.channels;
  const fields = (
    <fieldset>
      <legend>{title}</legend>
      <label className="choice">
        <input type="checkbox" checked disabled />
        <span>Show it under Notifications</span>
      </label>
      {data?.mail && (
        <label className="choice">
          <input
            type="checkbox"
            checked={value.mail}
            onChange={(e) => setValue({ ...value, mail: e.target.checked })}
          />
          <span>Send me an email</span>
        </label>
      )}
      {data?.channels.map(({ id, name }) => (
        <label key={id} className="choice">
          <input
            type="checkbox"
            checked={known.includes(id)}
            onChange={(e) =>
              setValue({
                ...value,
                channels: e.target.checked ? [...known, id] : known.filter((other) => other !== id),
              })
            }
          />
          <span>Send it to {name}</span>
        </label>
      ))}
      {data && !data.mail && data.channels.length === 0 && (
        <small className="muted">An admin can also add email, Slack and Teams, under Email and channels.</small>
      )}
      <label className="choice">
        <input type="checkbox" checked={value.good} onChange={(e) => setValue({ ...value, good: e.target.checked })} />
        <span>{good}</span>
      </label>
    </fieldset>
  );
  return { fields, value: { ...value, channels: known } };
}
