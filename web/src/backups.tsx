import { DatabaseBackup, Download, RotateCcw, Trash2, Upload } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, linkHere, messageOf } from "./api";
import { formatSize } from "./data";
import { KeepVersions } from "./table-history";
import { DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";

type Backup = {
  name: string;
  kind: "manual" | "daily" | "before-restore" | "uploaded";
  size: number;
  made_at: string;
  problem: string | null;
  /** Whether its passwords and keys can be read here: yes, only with its password, or not at all. */
  secrets: "here" | "password" | "lost";
  tables?: number;
  files?: number;
  people?: number;
};
type Work = {
  kind: "backup" | "restore";
  text: string;
  done: number;
  total: number;
  ended: boolean;
  error: string | null;
};
type Settings = { daily: boolean; keep: number; zone: string; password: boolean };
type All = { backups: Backup[]; settings: Settings; work: Work | null; free: number; folder: string; usable: boolean };

const KINDS = {
  manual: "Made by hand",
  daily: "Daily",
  "before-restore": "Made before a restore",
  uploaded: "Uploaded",
};
const many = (count: number, one: string, more = `${one}s`) => `${count.toLocaleString()} ${count === 1 ? one : more}`;
const moment = (time: string) => new Date(time).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

/** Asks again while something is going on. During a restore LakeDojo answers nothing else. */
function useBackups() {
  const [data, setData] = useState<All>();
  const [error, setError] = useState("");
  const [closed, setClosed] = useState(false);
  const [turn, setTurn] = useState(0);
  const reload = useCallback(() => setTurn((n) => n + 1), []);
  useEffect(() => {
    let timer = 0;
    let current = true;
    const later = () => {
      timer = window.setTimeout(reload, 1000);
    };
    api<All>("/backups").then(
      (all) => {
        if (!current) return;
        setData(all);
        setError("");
        setClosed(false);
        if (all.work && !all.work.ended) later();
      },
      (e) => {
        if (!current) return;
        if (e instanceof ApiError && e.status === 503) {
          setClosed(true);
          later();
        } else setError(messageOf(e));
      },
    );
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [turn, reload]);
  return { data, error, closed, reload };
}

export function BackupsPage() {
  const { data, error, closed, reload } = useBackups();
  const [dialog, setDialog] = useState<{ delete: Backup } | { restore: Backup }>();
  const [problem, setProblem] = useState("");
  const [uploading, setUploading] = useState(false);
  const file = useRef<HTMLInputElement>(null);

  async function act(work: () => Promise<unknown>) {
    setProblem("");
    try {
      await work();
    } catch (e) {
      setProblem(messageOf(e));
    }
    reload();
  }

  if (closed)
    return (
      <section className="empty">
        <RotateCcw size={36} />
        <h1>Putting back the backup…</h1>
        <p>LakeDojo is closed for everyone until this is done. Then you sign in again.</p>
      </section>
    );

  const busy = uploading || !!(data?.work && !data.work.ended);
  return (
    <>
      <div className="title-row">
        <h1>Backups</h1>
        <div className="buttons">
          <input
            ref={file}
            type="file"
            accept=".zip"
            hidden
            aria-label="Backup file"
            onChange={async (e) => {
              const chosen = e.target.files?.[0];
              e.target.value = "";
              if (!chosen) return;
              setUploading(true);
              await act(() => api("/backups/upload", "POST", chosen));
              setUploading(false);
            }}
          />
          <button disabled={busy || !data?.usable} onClick={() => file.current?.click()}>
            <Upload size={18} /> {uploading ? "Uploading…" : "Upload a backup"}
          </button>
          <button
            className="primary"
            disabled={busy || !data?.usable}
            onClick={() => act(() => api("/backups", "POST"))}
          >
            <DatabaseBackup size={18} /> Back up now
          </button>
        </div>
      </div>
      <p className="muted about">
        A backup is one file with everything: tables, files, notebooks, queries, dashboards, jobs, people and settings.
        Anyone who has the file can read all of it, also private queries, so keep it in a safe place. Earlier versions
        of tables are not in it.
      </p>
      <ErrorText>{error || problem}</ErrorText>
      {data && !data.usable && (
        <ErrorText>
          LakeDojo can't write in the folder for backups, {data.folder}. The guide in docs/ says how to set it.
        </ErrorText>
      )}
      {data?.work && <WorkLine work={data.work} />}
      {data?.usable && (
        <>
          {data.backups.length === 0 ? (
            <p className="muted">There are no backups yet.</p>
          ) : (
            <ul className="card list">
              {data.backups.map((backup) => (
                <li key={backup.name}>
                  <span className="grow">
                    <strong>{moment(backup.made_at)}</strong> <span className="muted">{KINDS[backup.kind]}</span>
                    <small className={backup.problem ? "error" : "muted"}>
                      {backup.problem ??
                        [
                          many(backup.tables ?? 0, "table"),
                          many(backup.files ?? 0, "file"),
                          many(backup.people ?? 0, "person", "people"),
                          formatSize(backup.size),
                        ].join(" · ")}
                    </small>
                  </span>
                  {!backup.problem && (
                    <button disabled={busy} onClick={() => setDialog({ restore: backup })}>
                      <RotateCcw size={16} /> Restore
                    </button>
                  )}
                  <a
                    className="button icon"
                    href={linkHere(`/api/backups/files/${backup.name}`)}
                    download={backup.name}
                    aria-label={`Download the backup of ${moment(backup.made_at)}`}
                    title="Download"
                  >
                    <Download size={18} />
                  </a>
                  <button
                    className="icon"
                    disabled={busy}
                    aria-label={`Delete the backup of ${moment(backup.made_at)}`}
                    title="Delete"
                    onClick={() => setDialog({ delete: backup })}
                  >
                    <Trash2 size={18} />
                  </button>
                </li>
              ))}
            </ul>
          )}
          <p className="muted note">
            These files are on the same computer as LakeDojo, with {formatSize(data.free)} free. Download one now and
            then, and keep it somewhere else.
          </p>
          <SettingsForm settings={data.settings} onSaved={reload} />
        </>
      )}
      <KeepVersions />
      {dialog && "delete" in dialog && (
        <DeleteDialog
          what={`the backup of ${moment(dialog.delete.made_at)}`}
          path={`/backups/files/${dialog.delete.name}`}
          onDone={() => {
            setDialog(undefined);
            reload();
          }}
        />
      )}
      {dialog && "restore" in dialog && (
        <RestoreDialog
          backup={dialog.restore}
          onDone={() => {
            setDialog(undefined);
            setProblem("");
            reload();
          }}
        />
      )}
    </>
  );
}

function WorkLine({ work }: { work: Work }) {
  if (!work.ended)
    return (
      <div className="card pad" role="status">
        <p>{work.text || "Starting"}…</p>
        <progress value={work.total ? work.done : undefined} max={work.total || undefined} />
      </div>
    );
  if (!work.error) return null;
  return (
    <ErrorText>
      {work.kind === "backup" ? "The last backup failed." : "The backup could not be put back."} {work.error}
    </ErrorText>
  );
}

function RestoreDialog({ backup, onDone }: { backup: Backup; onDone: () => void }) {
  return (
    <Dialog title={`Go back to ${moment(backup.made_at)}?`} onClose={onDone}>
      <Form
        danger
        submit="Replace everything"
        onCancel={onDone}
        action={async ({ password }) => {
          await api(`/backups/files/${backup.name}/restore`, "POST", { password: password || null });
          onDone();
        }}
      >
        <p>
          Everything that is in LakeDojo now is replaced by what is in this backup, for everyone. What was added since
          then is gone. LakeDojo first makes a backup of how it is now.
        </p>
        <p>
          What is running stops, and nobody can use LakeDojo until it is done. Then everyone signs in again, with the
          password that they had when the backup was made.
        </p>
        {backup.secrets === "password" && (
          <Field
            label="Password of the backup"
            name="password"
            type="password"
            autoComplete="off"
            hint="It comes from another installation. Without this, passwords of connections and API keys have to be entered again."
          />
        )}
        {backup.secrets === "lost" && (
          <p className="error">
            It comes from another installation and was made without a password. So the passwords of connections and the
            API keys have to be entered again afterwards.
          </p>
        )}
      </Form>
    </Dialog>
  );
}

function SettingsForm({ settings, onSaved }: { settings: Settings; onSaved: () => void }) {
  const [daily, setDaily] = useState(settings.daily);
  const [saved, setSaved] = useState(false);
  return (
    <>
      <h2 className="section">Settings</h2>
      <div className="card pad" onChange={() => setSaved(false)}>
        <Form
          submit="Save"
          action={async ({ keep, password, none }) => {
            await api("/backups/settings", "PUT", {
              daily,
              keep: Number(keep ?? settings.keep),
              zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
              password: none ? "" : password || null,
            });
            setSaved(true);
            onSaved();
          }}
        >
          <label className="choice">
            <input type="checkbox" checked={daily} onChange={(e) => setDaily(e.target.checked)} />
            <span>
              Back up every night at 3:00
              <small className="muted">If the computer is off then, it happens when LakeDojo starts again.</small>
            </span>
          </label>
          {daily && (
            <Field
              label="Daily backups to keep"
              name="keep"
              type="number"
              min={1}
              max={365}
              defaultValue={settings.keep}
              required
            />
          )}
          <Field
            label={settings.password ? "New password for backups" : "Password for backups (optional)"}
            name="password"
            type="password"
            minLength={8}
            autoComplete="new-password"
            hint="Needed only to bring the passwords of connections and the API keys to another computer. It doesn't hide the rest of the file."
          />
          {settings.password && (
            <label className="choice">
              <input type="checkbox" name="none" />
              <span>Use no password any more</span>
            </label>
          )}
          {saved && <p role="status">Saved.</p>}
        </Form>
      </div>
    </>
  );
}
