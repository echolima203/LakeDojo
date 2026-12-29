import { Plus, Send, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, messageOf } from "./api";
import { useData } from "./data";
import type { Channel } from "./notify";
import { DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";

type Mail = {
  host: string;
  port: number;
  encryption: "starttls" | "tls" | "none";
  username: string;
  has_password: boolean;
  sender: string;
  problem: string | null;
};

type Settings = { mail: Mail | null; address: string | null; channels: (Channel & { problem: string | null })[] };

const KINDS = {
  slack: {
    name: "Slack",
    hint: "In Slack, make an app with an incoming webhook for the channel, and copy its address.",
    example: "https://hooks.slack.com/services/…",
  },
  teams: {
    name: "Microsoft Teams",
    hint: "In Teams, open Workflows for the channel and choose the one that posts when a webhook request is received. Copy its address.",
    example: "https://….logic.azure.com/workflows/…",
  },
  other: {
    name: "Another service",
    hint: "It gets a POST with JSON: title, text and link.",
    example: "https://example.com/hook",
  },
};

/** Admins decide how messages about jobs and alerts can leave LakeDojo. */
export function NotificationSettingsPage() {
  const { data, error, reload } = useData<Settings>("/notifications");
  const [dialog, setDialog] = useState<"mail" | "no-mail" | "channel" | { delete: Channel }>();
  const [said, setSaid] = useState<{ about: string; text: string; failed: boolean }>();
  const [busy, setBusy] = useState(false);

  async function test(about: string, path: string) {
    setBusy(true);
    setSaid(undefined);
    try {
      await api(`${path}/test`, "POST");
      setSaid({ about, text: about === "mail" ? "Sent to your own address." : "Sent.", failed: false });
    } catch (e) {
      setSaid({ about, text: messageOf(e), failed: true });
    } finally {
      setBusy(false);
      reload();
    }
  }
  const result = (about: string) =>
    said?.about === about && (said.failed ? <ErrorText>{said.text}</ErrorText> : <p role="status">{said.text}</p>);
  const close = () => {
    setDialog(undefined);
    reload();
  };

  return (
    <>
      <div className="title-row">
        <h1>Email and channels</h1>
      </div>
      <p className="muted about">
        People choose for each job and alert who hears of it. A channel only gets the name, the value of an alert and a
        link. Error messages can quote your data, so they only go to the owner.
      </p>
      <ErrorText>{error}</ErrorText>
      {data && (
        <>
          <div className="title-row section">
            <h2>Email</h2>
            <div className="buttons">
              {data.mail && (
                <>
                  <button onClick={() => setDialog("no-mail")}>Turn off</button>
                  <button disabled={busy} onClick={() => test("mail", "/notifications/mail")}>
                    <Send size={16} /> Send a test
                  </button>
                </>
              )}
              <button className={data.mail ? "" : "primary"} onClick={() => setDialog("mail")}>
                {data.mail ? "Change" : "Set up email"}
              </button>
            </div>
          </div>
          {data.mail ? (
            <p>
              From {data.mail.sender}, through {data.mail.host}
            </p>
          ) : (
            <p className="muted">
              LakeDojo sends no email yet. It needs a mail server, such as the one of your company.
            </p>
          )}
          {result("mail")}
          {data.mail?.problem && said?.about !== "mail" && (
            <ErrorText>The last email could not be sent. {data.mail.problem}</ErrorText>
          )}
          <div className="title-row section">
            <h2>Channels</h2>
            <button onClick={() => setDialog("channel")}>
              <Plus size={18} /> Add a channel
            </button>
          </div>
          {data.channels.length === 0 && <p className="muted">Add a channel in Slack or Teams, or another service.</p>}
          {data.channels.length > 0 && (
            <ul className="card list">
              {data.channels.map((channel) => (
                <li key={channel.id}>
                  <span className="grow">
                    <strong>{channel.name}</strong> <span className="muted">{KINDS[channel.kind].name}</span>
                    {result(String(channel.id))}
                    {channel.problem && said?.about !== String(channel.id) && (
                      <ErrorText>The last message could not be sent. {channel.problem}</ErrorText>
                    )}
                  </span>
                  <button
                    disabled={busy}
                    onClick={() => test(String(channel.id), `/notifications/channels/${channel.id}`)}
                  >
                    <Send size={16} /> Test
                  </button>
                  <button
                    className="icon"
                    title="Delete"
                    aria-label={`Delete ${channel.name}`}
                    onClick={() => setDialog({ delete: channel })}
                  >
                    <Trash2 size={16} />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {dialog === "mail" && data && <MailDialog settings={data} onDone={close} />}
      {dialog === "no-mail" && <DeleteDialog what="the mail settings" path="/notifications/mail" onDone={close} />}
      {dialog === "channel" && <ChannelDialog address={data?.address} onDone={close} />}
      {typeof dialog === "object" && (
        <DeleteDialog what={dialog.delete.name} path={`/notifications/channels/${dialog.delete.id}`} onDone={close} />
      )}
    </>
  );
}

const OwnAddress = ({ address }: { address?: string | null }) => (
  <Field
    label="Address of LakeDojo"
    name="address"
    type="url"
    defaultValue={address ?? location.origin}
    hint="For the links in the messages. It must work for the people who get them."
    required
  />
);

function MailDialog({ settings, onDone }: { settings: Settings; onDone: () => void }) {
  const { mail } = settings;
  const [encryption, setEncryption] = useState(mail?.encryption ?? "starttls");
  const [port, setPort] = useState(String(mail?.port ?? 587));
  return (
    <Dialog title="Email" onClose={onDone}>
      <Form
        submit="Save"
        onCancel={onDone}
        action={async (values) => {
          await api("/notifications/mail", "PUT", {
            ...values,
            port: Number(port),
            encryption,
            password: values.password || null,
          });
          onDone();
        }}
      >
        <Field
          label="Mail server"
          name="host"
          defaultValue={mail?.host}
          placeholder="smtp.example.com"
          autoComplete="off"
          required
        />
        <label className="field">
          <b>Encryption</b>
          <select
            value={encryption}
            onChange={(e) => {
              const chosen = e.target.value as Mail["encryption"];
              setEncryption(chosen);
              setPort({ starttls: "587", tls: "465", none: "25" }[chosen]);
            }}
          >
            <option value="starttls">STARTTLS (most servers)</option>
            <option value="tls">TLS from the start</option>
            <option value="none">None, only inside your own network</option>
          </select>
        </label>
        <Field
          label="Port"
          type="number"
          min={1}
          max={65535}
          value={port}
          onChange={(e) => setPort(e.target.value)}
          required
        />
        <Field label="User name (optional)" name="username" defaultValue={mail?.username} autoComplete="off" />
        <Field
          label={mail?.has_password ? "New password (optional)" : "Password (optional)"}
          name="password"
          type="password"
          autoComplete="new-password"
          hint={
            mail?.has_password
              ? "Leave this empty to keep the one that is saved."
              : "Gmail and some other services need an app password here, not your normal one."
          }
        />
        <Field
          label="Send from"
          name="sender"
          type="email"
          defaultValue={mail?.sender}
          placeholder="lakedojo@example.com"
          required
        />
        <OwnAddress address={settings.address} />
      </Form>
    </Dialog>
  );
}

function ChannelDialog({ address, onDone }: { address?: string | null; onDone: () => void }) {
  const [kind, setKind] = useState<Channel["kind"]>("slack");
  return (
    <Dialog title="Add a channel" onClose={onDone}>
      <Form
        submit="Add"
        onCancel={onDone}
        action={async (values) => {
          await api("/notifications/channels", "POST", { ...values, kind });
          onDone();
        }}
      >
        <label className="field">
          <b>Service</b>
          <select value={kind} onChange={(e) => setKind(e.target.value as Channel["kind"])}>
            {Object.entries(KINDS).map(([value, { name }]) => (
              <option key={value} value={value}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <Field
          label="Name"
          name="name"
          placeholder="Data team"
          hint="People choose it by this name."
          autoComplete="off"
          maxLength={100}
          required
        />
        <Field
          key={kind}
          label="Webhook address"
          name="url"
          type="url"
          placeholder={KINDS[kind].example}
          hint={`${KINDS[kind].hint} It is like a password: everyone who knows it can write there.`}
          autoComplete="off"
          required
        />
        <OwnAddress address={address} />
      </Form>
    </Dialog>
  );
}
