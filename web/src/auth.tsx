import { type ReactNode, useEffect, useState } from "react";
import { api, ApiError, type User } from "./api";
import { type SsoDoor, ssoName } from "./sso";
import { Field, Form, Logo } from "./ui";

export const PASSWORD_HINT = "At least 10 characters.";

function AuthPage({ title, intro, children }: { title: string; intro: string; children: ReactNode }) {
  return (
    <main className="auth">
      <Logo />
      <div className="card">
        <h1>{title}</h1>
        <p className="muted">{intro}</p>
        {children}
      </div>
    </main>
  );
}

export function SetupPage({ onDone, onAlreadySetUp }: { onDone: (user: User) => void; onAlreadySetUp: () => void }) {
  return (
    <AuthPage title="Welcome to LakeDojo" intro="Create the first account. It will be the admin, who can add other people.">
      <Form
        submit="Create account"
        action={async (values) => {
          try {
            onDone(await api<User>("/setup", "POST", values));
          } catch (e) {
            if (e instanceof ApiError && e.status === 409) onAlreadySetUp();
            else throw e;
          }
        }}
      >
        <Field label="Name" name="name" autoComplete="name" maxLength={100} required autoFocus />
        <Field label="Email" name="email" type="email" autoComplete="username" required />
        <Field
          label="Password"
          name="password"
          type="password"
          autoComplete="new-password"
          hint={PASSWORD_HINT}
          minLength={10}
          required
        />
      </Form>
    </AuthPage>
  );
}

const SSO_PROBLEMS: Record<string, string> = {
  cancelled: "You did not finish signing in there. Try again.",
  expired: "That took too long, or it started in another browser. Try again.",
  no_account: "You have no account in LakeDojo yet. Ask your admin to add you.",
  no_email: "Your company’s sign-in did not tell LakeDojo your email address. Ask your admin.",
  off: "Your account in LakeDojo is turned off. Ask your admin.",
  other_person: "This email address belonged to someone else here before. Ask your admin.",
  failed: "Single sign-on did not work. Try again, or ask your admin.",
};

/** What went wrong on the way back from the identity provider. The address says it once. */
function ssoProblem(): string {
  const address = new URL(location.href);
  const code = address.searchParams.get("sso");
  if (!code) return "";
  address.searchParams.delete("sso");
  history.replaceState(history.state, "", address);
  return SSO_PROBLEMS[code] ?? SSO_PROBLEMS.failed;
}

export function SignInPage({ onDone }: { onDone: (user: User) => void }) {
  const [sso, setSso] = useState<SsoDoor>();
  const [problem] = useState(ssoProblem);
  const [withPassword, setWithPassword] = useState(false);
  useEffect(() => {
    api<SsoDoor>("/sso/sign-in").then(setSso, () => setSso({ on: false }));
  }, []);
  const passwordForm = (
    <Form submit="Sign in" action={async (values) => onDone(await api<User>("/login", "POST", values))}>
      <Field label="Email" name="email" type="email" autoComplete="username" required autoFocus />
      <Field label="Password" name="password" type="password" autoComplete="current-password" required />
    </Form>
  );
  if (!sso?.on) {
    return (
      <AuthPage title="Sign in" intro="No account or forgot your password? Ask your admin.">
        {problem && (
          <p role="alert" className="error">
            {problem}
          </p>
        )}
        {sso && passwordForm}
      </AuthPage>
    );
  }
  const onlyAdmins = sso.passwords === "admins";
  return (
    <AuthPage title="Sign in" intro="Use the account of your company.">
      {problem && (
        <p role="alert" className="error">
          {problem}
        </p>
      )}
      <div className="form">
        <div className="actions">
          <a className="button primary" href="/api/sso/start">
            Sign in with {ssoName(sso.label)}
          </a>
        </div>
      </div>
      {onlyAdmins && !withPassword ? (
        <p className="muted sso-other">
          <button type="button" className="link" onClick={() => setWithPassword(true)}>
            Admin? Sign in with a password
          </button>
        </p>
      ) : (
        <>
          <p className="muted sso-other">{onlyAdmins ? "For admins of LakeDojo:" : "Or with your password for LakeDojo:"}</p>
          {passwordForm}
        </>
      )}
    </AuthPage>
  );
}
