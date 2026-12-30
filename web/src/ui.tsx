import { type FormEvent, type InputHTMLAttributes, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { api, messageOf } from "./api";

export function Logo() {
  return (
    <picture className="logo">
      <source srcSet="/brand/lakedojo-horizontal-dark.svg" media="(prefers-color-scheme: dark)" />
      <img src="/brand/lakedojo-horizontal.svg" alt="LakeDojo" />
    </picture>
  );
}

/** Shifu's face, for the places where the whole picture would be too small. */
export function ShifuFace({ size = 20 }: { size?: number }) {
  return <img className="face" src="/brand/shifu-face.webp" alt="" width={size} height={size} />;
}

export function Field({
  label,
  hint,
  ...input
}: { label: string; hint?: string } & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input id={id} aria-describedby={hint ? `${id}-hint` : undefined} {...input} />
      {hint && (
        <small id={`${id}-hint`} className="muted">
          {hint}
        </small>
      )}
    </div>
  );
}

/** A form that shows server errors and blocks double clicks. */
export function Form({
  action,
  submit,
  danger,
  children,
  onCancel,
}: {
  action: (values: Record<string, string>) => Promise<void>;
  submit: string;
  /** The button is red, for something that can lose data. */
  danger?: boolean;
  children: ReactNode;
  onCancel?: () => void;
}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>;
    setBusy(true);
    setError("");
    try {
      await action(values);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={send} className="form">
      {children}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="actions">
        {onCancel && (
          <button type="button" onClick={onCancel}>
            Cancel
          </button>
        )}
        <button className={danger ? "danger" : "primary"} disabled={busy}>
          {submit}
        </button>
      </div>
    </form>
  );
}

export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  return (
    <dialog ref={ref} aria-labelledby={titleId} onCancel={onClose}>
      <h2 id={titleId}>{title}</h2>
      {children}
    </dialog>
  );
}

export function ErrorText({ children }: { children?: ReactNode }) {
  return children ? (
    <p role="alert" className="error">
      {children}
    </p>
  ) : null;
}

/** For what the trash keeps for a while. */
export const TO_TRASH = "It goes to the trash, where you can restore it for a while.";

export function DeleteDialog({
  what,
  path,
  note = "This can't be undone.",
  onDone,
}: {
  what: string;
  path: string;
  note?: string;
  onDone: (deleted: boolean) => void;
}) {
  return (
    <Dialog title={`Delete ${what}?`} onClose={() => onDone(false)}>
      <Form
        submit="Delete"
        onCancel={() => onDone(false)}
        action={async () => {
          await api(path, "DELETE");
          onDone(true);
        }}
      >
        <p>{note}</p>
      </Form>
    </Dialog>
  );
}

/** Copies the text of a field. */
export async function copyFrom(input: HTMLInputElement): Promise<boolean> {
  input.select();
  // The clipboard is closed to pages over plain http, but the old way still works there.
  return (navigator.clipboard?.writeText(input.value) ?? Promise.reject()).then(
    () => true,
    () => document.execCommand("copy"),
  );
}
