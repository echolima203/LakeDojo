import { GitBranch, GitCommitHorizontal, GitPullRequest, GitPullRequestArrow, KeyRound, Unlink } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, messageOf } from "./api";
import { type Item, useData } from "./data";
import { Dialog, ErrorText, Field, Form } from "./ui";

export type GitFolder = { folder_id: number; url: string; branch: string; has_token: boolean };
type Change = { path: string; change: "added" | "changed" | "deleted" };
type Merged = { conflicts: string[]; changed: number; skipped: number };

type PullRequest = { number: number; title: string; url: string | null; state: "open" | "closed" | "merged" };

const NAMES = { added: "New", changed: "Changed", deleted: "Deleted" };
const files = (count: number) => `${count} ${count === 1 ? "file" : "files"}`;

export function AddGitDialog({ parent, onDone }: { parent: number | null; onDone: (added?: GitFolder) => void }) {
  return (
    <Dialog title="Add Git folder" onClose={() => onDone()}>
      <Form
        submit="Add"
        onCancel={() => onDone()}
        action={async (values) => onDone(await api<GitFolder>("/git", "POST", { ...values, parent_id: parent }))}
      >
        <p className="muted">
          This brings the queries (.sql), notebooks (.ipynb) and dashboards (.dashboard.json) of a repository into
          a folder. Your changes go to Git only when you commit them.
        </p>
        <Field
          label="Address of the repository"
          name="url"
          type="url"
          placeholder="https://github.com/you/reports"
          pattern="https?://.+/.+"
          autoComplete="off"
          autoFocus
          required
        />
        <Field label="Branch" name="branch" hint="Leave empty for the main one." autoComplete="off" maxLength={200} />
        <TokenField hint="Needed for a private repository, and to push. It is stored encrypted." />
      </Form>
    </Dialog>
  );
}

function TokenField({ hint }: { hint: string }) {
  return (
    <>
      <Field label="Access token" name="token" type="password" autoComplete="new-password" maxLength={1000} hint={hint} />
      <p className="muted note">
        On GitHub, make a{" "}
        <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noreferrer">
          fine-grained token
        </a>{" "}
        for this repository only, with "Contents: read and write". Add
        "Pull requests: read and write" to open pull requests from here.
      </p>
    </>
  );
}

/** What a Git folder follows, and what is different here. */
export function GitBar({ folder, items, onChanged }: { folder: GitFolder; items: Item[]; onChanged: () => void }) {
  const state = useData<GitFolder & { changes: Change[] }>(`/git/${folder.folder_id}`);
  const { reload } = state;
  const compared = useRef(items);
  useEffect(() => {
    // Something was renamed, moved or deleted, so look again at what is different.
    if (compared.current !== items) reload();
    compared.current = items;
  }, [items, reload]);
  const [open, setOpen] = useState<"commit" | "token" | "disconnect" | "branch" | "pull-request" | { conflicts: string[]; branch: string }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const changes = state.data?.changes ?? [];
  const path = `/git/${folder.folder_id}`;

  async function pull(keep: Record<string, string>, branch = "") {
    const merged = await api<Merged>(`${path}/pull`, "POST", { keep, branch });
    if (merged.conflicts.length > 0) return setOpen({ conflicts: merged.conflicts, branch });
    setOpen(undefined);
    if (branch) setNews(`This folder now follows ${branch}.`);
    else setNews(merged.changed === 0 ? "You already have the newest version." : `Pulled ${files(merged.changed)}.`);
    onChanged();
  }

  async function startPull() {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await pull({});
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card git-bar" aria-label="Git">
      <div className="git-where">
        <a href={folder.url} target="_blank" rel="noreferrer">
          {folder.url.replace(/^https?:\/\//, "")}
        </a>
        <button className="link" title="Change branch" onClick={() => setOpen("branch")}>
          <GitBranch size={14} /> {state.data?.branch ?? folder.branch}
        </button>
      </div>
      <div className="buttons">
        <button className="icon" title="Change token" aria-label="Change token" onClick={() => setOpen("token")}>
          <KeyRound size={18} />
        </button>
        <button className="icon" title="Disconnect from Git" aria-label="Disconnect from Git" onClick={() => setOpen("disconnect")}>
          <Unlink size={18} />
        </button>
        <button disabled={busy} onClick={startPull}>
          <GitPullRequestArrow size={18} /> {busy ? "Pulling…" : "Pull"}
        </button>
        {/^https:\/\/(www\.)?(github\.com|gitlab\.com|bitbucket\.org)\//.test(folder.url) && (
          <button onClick={() => setOpen("pull-request")}>
            <GitPullRequest size={18} /> Pull request
          </button>
        )}
        <button className="primary" disabled={changes.length === 0} onClick={() => setOpen("commit")}>
          <GitCommitHorizontal size={18} /> {changes.length > 0 ? `Commit ${files(changes.length)}` : "Nothing to commit"}
        </button>
      </div>
      <ErrorText>{error || state.error}</ErrorText>
      {news && <p role="status">{news}</p>}
      {open === "commit" && (
        <CommitDialog
          path={path}
          branch={state.data!.branch}
          changes={changes}
          onDone={(done) => {
            setOpen(undefined);
            if (!done) return;
            setNews(`Pushed to ${done.branch}.`);
            onChanged();
          }}
        />
      )}
      {open === "branch" && (
        <BranchDialog
          path={path}
          branch={state.data?.branch ?? folder.branch}
          onClose={() => setOpen(undefined)}
          onChoose={(branch) => pull({}, branch)}
        />
      )}
      {open === "pull-request" && (
        <PullRequestDialog
          path={path}
          branch={state.data?.branch ?? folder.branch}
          uncommitted={changes.length}
          onClose={() => setOpen(undefined)}
        />
      )}
      {open === "token" && (
        <Dialog title="Change token" onClose={() => setOpen(undefined)}>
          <Form
            submit="Save"
            onCancel={() => setOpen(undefined)}
            action={async (values) => {
              await api(`${path}/token`, "PUT", values);
              setOpen(undefined);
              onChanged();
            }}
          >
            <TokenField
              hint={folder.has_token ? "This replaces the saved one. Leave it empty to remove it." : "It is stored encrypted."}
            />
          </Form>
        </Dialog>
      )}
      {open === "disconnect" && (
        <Dialog title="Disconnect from Git?" onClose={() => setOpen(undefined)}>
          <Form
            submit="Disconnect"
            onCancel={() => setOpen(undefined)}
            action={async () => {
              await api(path, "DELETE");
              setOpen(undefined);
              onChanged();
            }}
          >
            <p>
              Your files stay here, in a normal folder. Nothing changes in the repository.
              {changes.length > 0 && ` ${files(changes.length)} with changes were not committed.`}
            </p>
          </Form>
        </Dialog>
      )}
      {typeof open === "object" && (
        <Dialog title="Changed on both sides" onClose={() => setOpen(undefined)}>
          <Form submit="Pull" onCancel={() => setOpen(undefined)} action={(values) => pull(values, open.branch)}>
            <p>You and someone else changed these files. Choose which version to keep. The other one is lost here.</p>
            {open.conflicts.map((file) => (
              <label key={file} className="field">
                <b>{file}</b>
                <select name={file} defaultValue="" required>
                  <option value="" disabled>
                    Choose…
                  </option>
                  <option value="mine">Mine{changes.find((c) => c.path === file)?.change === "deleted" && ", deleted"}</option>
                  <option value="theirs">The one in Git</option>
                </select>
              </label>
            ))}
          </Form>
        </Dialog>
      )}
    </section>
  );
}

function BranchDialog({
  path,
  branch,
  onClose,
  onChoose,
}: {
  path: string;
  branch: string;
  onClose: () => void;
  onChoose: (branch: string) => Promise<void>;
}) {
  const branches = useData<string[]>(`${path}/branches`);
  return (
    <Dialog title="Change branch" onClose={onClose}>
      <Form
        submit="Change"
        onCancel={onClose}
        action={async (values) => {
          if (!values.branch || values.branch === branch) throw new Error("Choose another branch.");
          await onChoose(values.branch);
        }}
      >
        <ErrorText>{branches.error}</ErrorText>
        {!branches.data && !branches.error && <p className="muted">Asking the Git server…</p>}
        {branches.data && (
          <label className="field">
            <b>Branch</b>
            <select name="branch" defaultValue={branch}>
              {branches.data.map((one) => (
                <option key={one}>{one}</option>
              ))}
            </select>
          </label>
        )}
        <p className="muted note">
          The files here become those of that branch. What you changed and did not commit stays. To make a new branch,
          commit your changes and give it a name there.
        </p>
      </Form>
    </Dialog>
  );
}

const STATES = { open: "Open", closed: "Closed", merged: "Merged" };

function PullRequestDialog({
  path,
  branch,
  uncommitted,
  onClose,
}: {
  path: string;
  branch: string;
  uncommitted: number;
  onClose: () => void;
}) {
  const about = useData<{ main: string | null; newest: PullRequest | null; can_open: boolean; page: string | null }>(
    `${path}/pull-request`,
  );
  const [opened, setOpened] = useState<PullRequest>();
  const newest = opened ?? about.data?.newest;
  const asks = about.data?.can_open && newest?.state !== "open";
  const shown = newest && (
    <p>
      <a href={newest.url ?? undefined} target="_blank" rel="noreferrer">
        {newest.title} #{newest.number}
      </a>{" "}
      <span className="tag">{STATES[newest.state]}</span>
    </p>
  );
  return (
    <Dialog title="Pull request" onClose={onClose}>
      {!about.data ? (
        about.error ? (
          <ErrorText>{about.error}</ErrorText>
        ) : (
          <p className="muted">Asking the Git server…</p>
        )
      ) : newest?.state === "open" ? (
        <>
          {shown}
          <p className="muted">
            {opened ? "It is open. " : `There is already one for ${branch}. `}
            Commits that you push to {branch} are added to it. People review and merge it on GitHub.
          </p>
        </>
      ) : asks ? (
        <Form
          submit="Open pull request"
          onCancel={onClose}
          action={async (values) => setOpened(await api<PullRequest>(`${path}/pull-request`, "POST", values))}
        >
          {shown}
          <p>
            This asks to bring <b>{branch}</b> into <b>{about.data.main}</b> on GitHub.
          </p>
          <Field label="Title" name="title" maxLength={250} autoComplete="off" autoFocus required />
          <label className="field">
            <b>What should people know? (optional)</b>
            <textarea name="text" rows={4} maxLength={20000} />
          </label>
          {uncommitted > 0 && (
            <p className="muted note">{files(uncommitted)} with changes are not committed, so they are not in it.</p>
          )}
        </Form>
      ) : about.data.page ? (
        <p>
          LakeDojo opens pull requests itself only on GitHub, with a token.{" "}
          <a href={about.data.page} target="_blank" rel="noreferrer">
            Open one for {branch} in your browser
          </a>
          .
        </p>
      ) : (
        <p>
          This folder follows <b>{branch}</b>, the main branch. To make a pull request, first commit your changes to a
          new branch.
        </p>
      )}
      {!asks && (
        <div className="actions">
          <button onClick={onClose}>Close</button>
        </div>
      )}
    </Dialog>
  );
}

function CommitDialog({
  path,
  branch,
  changes,
  onDone,
}: {
  path: string;
  branch: string;
  changes: Change[];
  onDone: (done?: { branch: string }) => void;
}) {
  const [left, setLeft] = useState<string[]>([]);
  return (
    <Dialog title="Commit and push" onClose={() => onDone()}>
      <Form
        submit="Commit and push"
        onCancel={() => onDone()}
        action={async ({ message, new_branch }) => {
          const paths = changes.map((change) => change.path).filter((one) => !left.includes(one));
          if (paths.length === 0) throw new Error("Choose at least one file.");
          onDone(await api<{ branch: string }>(`${path}/commit`, "POST", { message, new_branch, paths }));
        }}
      >
        <fieldset>
          <legend>Files</legend>
          {changes.map(({ path: file, change }) => (
            <label key={file} className="choice">
              <input
                type="checkbox"
                checked={!left.includes(file)}
                onChange={(e) => setLeft(e.target.checked ? left.filter((one) => one !== file) : [...left, file])}
              />
              <span>
                {file} <span className="tag">{NAMES[change]}</span>
              </span>
            </label>
          ))}
        </fieldset>
        <Field label="What did you change?" name="message" maxLength={5000} autoComplete="off" autoFocus required />
        <Field
          label="New branch (optional)"
          name="new_branch"
          maxLength={200}
          autoComplete="off"
          hint={`Leave empty to push to ${branch}. This folder follows the new branch after that.`}
        />
        <p className="muted note">The commit shows your name and email address. Results of cells are not included.</p>
      </Form>
    </Dialog>
  );
}
