import { Copy } from "lucide-react";
import { useRef, useState } from "react";
import { api, messageOf } from "./api";
import { useData } from "./data";
import { copyFrom, ErrorText, Field, Form } from "./ui";

type Test = { ok: boolean; message: string; email: string | null; at: string };
type Settings = {
  enabled: boolean;
  issuer: string;
  client_id: string;
  has_secret: boolean;
  label: string;
  claim: string;
  create_accounts: boolean;
  domains: string[];
  new_workspace: number | null;
  new_role: "editor" | "viewer";
  passwords: "all" | "admins";
  last_test: Test | null;
};

/** What the sign-in page may know. */
export type SsoDoor = { on: false } | { on: true; label: string; passwords: "all" | "admins" };

export const ssoName = (label: string) => label || "single sign-on";

/** Admins let people sign in through the company's identity provider. */
export function SsoPage({ myEmail }: { myEmail: string }) {
  const { data, error } = useData<Settings>("/sso");
  const workspaces = useData<{ id: number; name: string }[]>("/workspaces");
  const [changed, setChanged] = useState<Settings>();
  const settings = changed ?? data;
  return (
    <>
      <div className="title-row">
        <h1>Single sign-on</h1>
      </div>
      <p className="muted about">
        People sign in at your company’s own sign-in page, such as Microsoft Entra ID, Google, Okta or Keycloak, instead
        of with a password for LakeDojo. It works with every identity provider that speaks OpenID Connect.
      </p>
      <ErrorText>{error || workspaces.error}</ErrorText>
      {settings && (
        <SsoSettings
          settings={settings}
          workspaces={workspaces.data ?? []}
          myEmail={myEmail}
          onChanged={setChanged}
        />
      )}
    </>
  );
}

function SsoSettings({
  settings,
  workspaces,
  myEmail,
  onChanged,
}: {
  settings: Settings;
  workspaces: { id: number; name: string }[];
  myEmail: string;
  onChanged: (settings: Settings) => void;
}) {
  const [create, setCreate] = useState(settings.create_accounts);
  const [saved, setSaved] = useState(false);
  const [secret, setSecret] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const redirect = useRef<HTMLInputElement>(null);
  const [copied, setCopied] = useState(false);
  const test = settings.last_test;
  const ready = settings.issuer && settings.client_id && settings.has_secret;

  async function testNow() {
    setBusy(true);
    setProblem("");
    try {
      const { address } = await api<{ address: string }>("/sso/test", "POST");
      location.assign(address);
    } catch (e) {
      setProblem(messageOf(e));
      setBusy(false);
    }
  }

  return (
    <>
      <section className="allowed">
        <h2>1. At your identity provider</h2>
        <p className="muted about">
          Add LakeDojo there as a web application. It asks for a redirect address, which is this one. Then it gives you
          a client ID and a client secret.
        </p>
        <div className="card pad">
          <div className="field">
            <label htmlFor="sso-redirect">Redirect address of LakeDojo</label>
            <div className="buttons">
              <input
                id="sso-redirect"
                ref={redirect}
                readOnly
                value={`${location.origin}/api/sso/callback`}
                className="grow"
              />
              <button
                type="button"
                onClick={async () => redirect.current && setCopied(await copyFrom(redirect.current))}
              >
                <Copy size={16} /> {copied ? "Copied" : "Copy"}
              </button>
            </div>
            <small className="muted">
              It is the address that you use for LakeDojo right now. If people use another one, open this page there.
            </small>
          </div>
        </div>
      </section>
      <section className="allowed">
        <h2>2. Settings</h2>
        <div className="card pad">
          <Form
            submit="Save"
            action={async (values) => {
              setSaved(false);
              onChanged(
                await api<Settings>("/sso", "PUT", {
                  issuer: values.issuer,
                  client_id: values.client_id,
                  client_secret: secret || null,
                  label: values.label,
                  claim: values.claim,
                  create_accounts: create,
                  domains: create ? (values.domains ?? "").split(/[\s,]+/).filter(Boolean) : settings.domains,
                  new_workspace: create ? Number(values.new_workspace) || null : settings.new_workspace,
                  new_role: create ? values.new_role : settings.new_role,
                  passwords: values.passwords,
                }),
              );
              setSecret("");
              setSaved(true);
            }}
          >
            <Field
              label="Issuer address"
              name="issuer"
              type="url"
              defaultValue={settings.issuer}
              autoComplete="off"
              required
              hint="Microsoft Entra ID: https://login.microsoftonline.com/<tenant ID>/v2.0 · Google: https://accounts.google.com · Okta: https://<your company>.okta.com"
            />
            <Field
              label="Client ID"
              name="client_id"
              defaultValue={settings.client_id}
              autoComplete="off"
              maxLength={300}
              required
            />
            <Field
              label="Client secret"
              name="client_secret"
              type="password"
              value={secret}
              onChange={(event) => setSecret(event.target.value)}
              autoComplete="off"
              maxLength={2000}
              required={!settings.has_secret}
              hint={
                settings.has_secret
                  ? "One is stored. Leave this empty to keep it."
                  : "LakeDojo stores it encrypted and never shows it again."
              }
            />
            <Field
              label="Name on the sign-in button (optional)"
              name="label"
              defaultValue={settings.label}
              maxLength={40}
              autoComplete="off"
              hint="Such as Microsoft or the name of your company. The button then says: Sign in with Microsoft."
            />
            <Field
              label="Claim with the email address (optional)"
              name="claim"
              defaultValue={settings.claim === "email" ? "" : settings.claim}
              maxLength={60}
              autoComplete="off"
              hint="Normally email. With Microsoft Entra ID, preferred_username can be needed when people have no mailbox."
            />
            <fieldset>
              <legend>Who can sign in this way?</legend>
              <label className="choice">
                <input type="radio" name="who" checked={!create} onChange={() => setCreate(false)} />
                <span>
                  Only people who have an account here
                  <small className="muted">
                    You add each person under Users, with the email address that the identity provider knows.
                  </small>
                </span>
              </label>
              <label className="choice">
                <input type="radio" name="who" checked={create} onChange={() => setCreate(true)} />
                <span>
                  Everyone whom the identity provider lets in
                  <small className="muted">
                    As in Databricks. LakeDojo makes an account at the first sign-in.
                  </small>
                </span>
              </label>
            </fieldset>
            {create && (
              <>
                <Field
                  label="Only these email domains (optional)"
                  name="domains"
                  defaultValue={settings.domains.join(", ")}
                  autoComplete="off"
                  hint="Such as example.com. With Google, always fill this in, or anyone with a Google account may get in."
                />
                <div className="field">
                  <label htmlFor="sso-workspace">New people start in</label>
                  <select id="sso-workspace" name="new_workspace" defaultValue={settings.new_workspace ?? ""}>
                    <option value="">No workspace, until an admin adds them to one</option>
                    {workspaces.map((one) => (
                      <option key={one.id} value={one.id}>
                        {one.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="sso-role">As</label>
                  <select id="sso-role" name="new_role" defaultValue={settings.new_role}>
                    <option value="viewer">Viewer</option>
                    <option value="editor">Editor</option>
                  </select>
                </div>
              </>
            )}
            <fieldset>
              <legend>Passwords, while single sign-on is on</legend>
              <label className="choice">
                <input type="radio" name="passwords" value="all" defaultChecked={settings.passwords === "all"} />
                <span>
                  Everyone who has a password can still use it
                  <small className="muted">Good while you try single sign-on out.</small>
                </span>
              </label>
              <label className="choice">
                <input type="radio" name="passwords" value="admins" defaultChecked={settings.passwords === "admins"} />
                <span>
                  Only admins of LakeDojo
                  <small className="muted">
                    Everyone else must come through the identity provider. Admins keep their passwords, so that trouble
                    there locks nobody out.
                  </small>
                </span>
              </label>
            </fieldset>
            {saved && (
              <p role="status">
                Saved.{!settings.enabled && " Single sign-on is off until a test sign-in has worked."}
              </p>
            )}
          </Form>
        </div>
      </section>
      <section className="allowed">
        <h2>3. Turn it on</h2>
        <p className="muted about">
          You sign in once at the identity provider yourself. When that works, single sign-on is on and the sign-in page
          gets its button. Nothing changes for passwords until then.
        </p>
        <div className="card pad form">
          <p>
            <span className="tag">{settings.enabled ? "on" : "off"}</span>{" "}
            {settings.enabled ? "People can sign in with single sign-on." : "Single sign-on is off."}
          </p>
          {test && (
            <p role="status" className={test.ok ? "notice" : "notice error"}>
              {test.ok ? (
                <>
                  The test on {new Date(test.at).toLocaleString()} worked. The identity provider sent {test.email}.
                  {test.email?.toLowerCase() !== myEmail.toLowerCase() &&
                    ` That is not the address of your account here (${myEmail}). Accounts are found by their address, so check how the addresses of your people are written.`}
                </>
              ) : (
                <>
                  The test on {new Date(test.at).toLocaleString()} failed. {test.message}
                </>
              )}
            </p>
          )}
          <ErrorText>{problem}</ErrorText>
          <div className="actions">
            {settings.enabled && (
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  api<Settings>("/sso/off", "POST").then(onChanged, (e) => setProblem(messageOf(e)))
                }
              >
                Turn off
              </button>
            )}
            <button type="button" className="primary" disabled={busy || !ready} onClick={testNow}>
              {settings.enabled ? "Test again" : "Test and turn on"}
            </button>
          </div>
          {!ready && <small className="muted">Save the settings first.</small>}
        </div>
      </section>
    </>
  );
}
