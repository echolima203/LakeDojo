import { Copy, KeyRound, Plus, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { api } from "./api";
import { useData } from "./data";
import { copyFrom, DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";

type Token = {
  id: number;
  name: string;
  can_change: boolean;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
};

const PERIODS = { "30": "30 days", "90": "90 days", "365": "One year", "": "No end" };

const example = (address: string) => `curl ${address}/api/v1/sql \\
  -H "Authorization: Bearer $LAKEDOJO_TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{"sql": "SELECT 1 AS one"}'`;

const REQUESTS = [
  ["POST /api/v1/sql", "Runs one SQL statement"],
  ["GET /api/v1/jobs", "Lists your jobs"],
  ["POST /api/v1/jobs/{job}/runs", "Starts a job"],
  ["GET /api/v1/jobs/{job}/runs/{run}", "Shows how a run is going"],
];

const day = (time: string) => new Date(time).toLocaleDateString();

/** Tokens let a person's own programs use LakeDojo. */
export function TokensPage() {
  const { data: tokens, error, reload } = useData<Token[]>("/tokens");
  const [open, setOpen] = useState<"new" | Token>();
  const [made, setMade] = useState<string>();
  return (
    <>
      <div className="title-row">
        <h1>API tokens</h1>
        <button className="primary" onClick={() => setOpen("new")}>
          <Plus size={18} /> New token
        </button>
      </div>
      <p className="muted about">
        With a token, a program of yours can run SQL and start your jobs. It sees what you can see.
      </p>
      <ErrorText>{error}</ErrorText>
      {tokens && tokens.length > 0 && (
        <ul className="card list">
          {tokens.map((token) => {
            const ended = token.expires_at && new Date(token.expires_at) < new Date();
            return (
              <li key={token.id}>
                <KeyRound size={18} />
                <span className="grow">
                  <b>{token.name}</b>
                  <small className="muted">
                    {token.can_change ? "Can read and change" : "Can only read"} ·{" "}
                    {token.last_used_at ? `Last used ${day(token.last_used_at)}` : "Never used"} ·{" "}
                    {token.expires_at ? `${ended ? "Ended" : "Works until"} ${day(token.expires_at)}` : "No end"}
                  </small>
                </span>
                <button
                  className="icon"
                  title="Delete"
                  aria-label={`Delete ${token.name}`}
                  onClick={() => setOpen(token)}
                >
                  <Trash2 size={18} />
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {tokens?.length === 0 && <p>You have no tokens yet.</p>}
      <h2 className="section">What a program can do</h2>
      <div className="card table">
        <table>
          <tbody>
            {REQUESTS.map(([request, about]) => (
              <tr key={request}>
                <td>
                  <code>{request}</code>
                </td>
                <td>{about}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h2 className="section">Example</h2>
      <pre className="card example">{example(location.origin)}</pre>
      {open === "new" && (
        <Dialog title="New token" onClose={() => setOpen(undefined)}>
          <Form
            submit="Create"
            onCancel={() => setOpen(undefined)}
            action={async ({ name, days, rights }) => {
              const token = await api<Token & { token: string }>("/tokens", "POST", {
                name,
                days: days ? Number(days) : null,
                can_change: rights === "all",
              });
              setOpen(undefined);
              setMade(token.token);
              reload();
            }}
          >
            <Field label="What is it for?" name="name" maxLength={100} autoComplete="off" autoFocus required />
            <fieldset>
              <legend>Rights</legend>
              <label className="choice">
                <input type="radio" name="rights" value="read" defaultChecked />
                <span>
                  Only read
                  <small className="muted">SELECT queries, and how your jobs are going.</small>
                </span>
              </label>
              <label className="choice">
                <input type="radio" name="rights" value="all" />
                <span>
                  Read and change
                  <small className="muted">Also change tables and start jobs, if you can do that yourself.</small>
                </span>
              </label>
            </fieldset>
            <label className="field">
              <b>Works for</b>
              <select name="days" defaultValue="90">
                {["30", "90", "365", ""].map((days) => (
                  <option key={days} value={days}>
                    {PERIODS[days as keyof typeof PERIODS]}
                  </option>
                ))}
              </select>
            </label>
          </Form>
        </Dialog>
      )}
      {made && <MadeDialog token={made} onClose={() => setMade(undefined)} />}
      {open && open !== "new" && (
        <DeleteDialog
          what={open.name}
          path={`/tokens/${open.id}`}
          onDone={(deleted) => {
            setOpen(undefined);
            if (deleted) reload();
          }}
        />
      )}
    </>
  );
}

function MadeDialog({ token, onClose }: { token: string; onClose: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [copied, setCopied] = useState(false);
  async function copy() {
    setCopied(await copyFrom(input.current!));
  }
  return (
    <Dialog title="Your new token" onClose={onClose}>
      <div className="form">
        <p>Copy it now. It is shown only this once.</p>
        <input
          ref={input}
          className="filter token"
          aria-label="Token"
          readOnly
          value={token}
          onFocus={(event) => event.target.select()}
        />
        <p className="muted">Anyone who has it can use LakeDojo as you, so keep it like a password.</p>
        <div className="actions">
          <button onClick={copy}>
            <Copy size={16} /> {copied ? "Copied" : "Copy"}
          </button>
          <button className="primary" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    </Dialog>
  );
}
