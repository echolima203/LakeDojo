import type { ReactNode } from "react";
import { api, ApiError, type User } from "./api";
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

export function SignInPage({ onDone }: { onDone: (user: User) => void }) {
  return (
    <AuthPage title="Sign in" intro="No account or forgot your password? Ask your admin.">
      <Form submit="Sign in" action={async (values) => onDone(await api<User>("/login", "POST", values))}>
        <Field label="Email" name="email" type="email" autoComplete="username" required autoFocus />
        <Field label="Password" name="password" type="password" autoComplete="current-password" required />
      </Form>
    </AuthPage>
  );
}
