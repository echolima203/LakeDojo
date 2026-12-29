import { Bot, Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, type User } from "./api";
import { useData } from "./data";
import { DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";

type Limits = { ask_above: number; at_most: number };
type Listed = Limits & { models: { name: string; model: string; sent_to: string }[] };
type Service = "claude" | "other";
type Saved = { id: number; name: string; service: Service; address: string | null; model: string; has_key: boolean };
type Settings = Limits & {
  models: Saved[];
  claude_models: Record<string, string>;
  has_claude_key: boolean;
  /** The model that Shifu uses, when it is not in the list. */
  shifu: Pick<Saved, "service" | "address" | "model"> | null;
};

const hostOf = (address: string) => /^https?:\/\/([^/]+)/.exec(address.trim())?.[1];

/** A name that people can write in ai_query, from the longer one of the service. */
const shortName = (model: string) => (model.split("/").at(-1) ?? "").replace(/[^\w.:-]/g, "-");

/** The models that people can ask from SQL and Python. Admins choose them. */
export function AiModelsPage({ user }: { user: User }) {
  const { data, error, reload } = useData<Listed>("/ai-models");
  const example = data?.models[0]?.name ?? "model";
  return (
    <>
      <div className="title-row">
        <h1>AI models</h1>
      </div>
      <p className="muted about">
        Ask an AI model something from SQL or Python: about one text, or about every row of a table. The text that you
        ask about goes to the company behind the model.
      </p>
      <ErrorText>{error}</ErrorText>
      {data &&
        (user.role === "admin" ? (
          <Manage onChange={reload} />
        ) : data.models.length ? (
          <div className="card table">
            <table>
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Model</th>
                  <th>Your text goes to</th>
                </tr>
              </thead>
              <tbody>
                {data.models.map((one) => (
                  <tr key={one.name}>
                    <td>{one.name}</td>
                    <td>{one.model}</td>
                    <td>{one.sent_to}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="muted">There are no models yet. Ask an admin to add one.</p>
        ))}
      {data && data.models.length > 0 && (
        <>
          <h2 className="section">How to use one</h2>
          <p className="muted">In a SQL cell or the SQL editor:</p>
          <pre className="card example">{`SELECT message, ai_query(
  '${example}',
  'Is this a complaint? Answer yes or no: ' || message
) AS complaint
FROM shop.messages
LIMIT 10`}</pre>
          <p className="muted">In a Python cell, for one text or a whole column:</p>
          <pre className="card example">{`df["complaint"] = ai_query(
    "${example}",
    "Is this a complaint? Answer yes or no: " + df["message"],
)`}</pre>
          <p className="muted">
            Each different text is one question, and LakeDojo counts them before it sends any. Above{" "}
            {data.ask_above.toLocaleString()} questions it asks you first. To keep the answers, save them in a table with
            CREATE TABLE … AS SELECT.
          </p>
        </>
      )}
    </>
  );
}

function Manage({ onChange }: { onChange: () => void }) {
  const { data, error, reload } = useData<Settings>("/ai-models/settings");
  const [dialog, setDialog] = useState<{ edit?: Partial<Saved>; remove?: Saved }>();
  const [saved, setSaved] = useState(false);
  const done = () => {
    setDialog(undefined);
    reload();
    onChange();
  };
  if (!data) return <ErrorText>{error}</ErrorText>;
  return (
    <div className="ai-models">
      {data.models.length === 0 && (
        <p className="muted">Nobody can use a model until you add one. The key stays on the server, and nobody sees it.</p>
      )}
      <div className="buttons">
        <button className={data.models.length ? undefined : "primary"} onClick={() => setDialog({ edit: {} })}>
          <Plus size={18} /> Add a model
        </button>
        {data.shifu && (
          <button onClick={() => setDialog({ edit: { ...data.shifu!, has_key: true } })}>
            <Bot size={18} /> Add the model that Shifu uses
          </button>
        )}
      </div>
      {data.models.length > 0 && (
        <div className="card table">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Model</th>
                <th>Texts go to</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {data.models.map((one) => (
                <tr key={one.id}>
                  <td>{one.name}</td>
                  <td>{data.claude_models[one.model] ?? one.model}</td>
                  <td>{one.service === "claude" ? "Anthropic" : hostOf(one.address ?? "")}</td>
                  <td>
                    <div className="buttons">
                      <button className="icon" aria-label={`Change ${one.name}`} title="Change" onClick={() => setDialog({ edit: one })}>
                        <Pencil size={18} />
                      </button>
                      <button className="icon" aria-label={`Delete ${one.name}`} title="Delete" onClick={() => setDialog({ remove: one })}>
                        <Trash2 size={18} />
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data.models.length > 0 && (
        <section className="allowed">
          <h2>Limits</h2>
          <div className="card pad">
            <Form
              submit="Save"
              action={async (values) => {
                setSaved(false);
                await api("/ai-models/limits", "PUT", {
                  ask_above: Number(values.ask_above),
                  at_most: Number(values.at_most),
                });
                setSaved(true);
                onChange();
              }}
            >
              <Field
                label="Questions without asking first"
                name="ask_above"
                type="number"
                min={0}
                defaultValue={data.ask_above}
                hint="Above this number, LakeDojo shows how many questions would go out, and waits for a yes."
                required
              />
              <Field
                label="Questions for one query or cell, at most"
                name="at_most"
                type="number"
                min={1}
                defaultValue={data.at_most}
                hint="Also for a job, where nobody can say yes."
                required
              />
              {saved && <p role="status">Saved.</p>}
            </Form>
          </div>
        </section>
      )}
      {dialog?.edit && <ModelDialog model={dialog.edit} settings={data} onDone={(changed) => (changed ? done() : setDialog(undefined))} />}
      {dialog?.remove && (
        <DeleteDialog
          what={dialog.remove.name}
          path={`/ai-models/${dialog.remove.id}`}
          onDone={(deleted) => (deleted ? done() : setDialog(undefined))}
        />
      )}
    </div>
  );
}

function ModelDialog({
  model,
  settings,
  onDone,
}: {
  model: Partial<Saved>;
  settings: Settings;
  onDone: (changed: boolean) => void;
}) {
  const claudeModels = Object.entries(settings.claude_models);
  const [service, setService] = useState<Service>(model.service ?? "claude");
  const [address, setAddress] = useState(model.address ?? "");
  const [chosen, setChosen] = useState(model.model ?? "");
  const [name, setName] = useState(model.name);
  const claude = service === "claude";
  const used = claude && !settings.claude_models[chosen] ? claudeModels[0][0] : chosen;
  const hasKey = claude ? settings.has_claude_key : !!model.has_key && address.trim() === model.address;
  const to = claude ? "Anthropic" : (hostOf(address) ?? "This service");
  return (
    <Dialog title={model.id ? `Change ${model.name}` : "Add an AI model"} onClose={() => onDone(false)}>
      <Form
        submit={model.id ? "Save" : "Add"}
        onCancel={() => onDone(false)}
        action={async (values) => {
          await api(model.id ? `/ai-models/${model.id}` : "/ai-models", model.id ? "PUT" : "POST", {
            name: values.name,
            service,
            address: claude ? null : address,
            model: used,
            key: values.key || null,
          });
          onDone(true);
        }}
      >
        <div className="field">
          <label htmlFor="service">Where the model runs</label>
          <select id="service" value={service} onChange={(e) => setService(e.target.value as Service)}>
            <option value="claude">Claude, from Anthropic</option>
            <option value="other">Another service, or your own computer</option>
          </select>
        </div>
        {claude ? (
          <div className="field">
            <label htmlFor="model">Model</label>
            <select id="model" value={used} onChange={(e) => setChosen(e.target.value)}>
              {claudeModels.map(([id, title]) => (
                <option key={id} value={id}>
                  {title}
                </option>
              ))}
            </select>
            <small className="muted">For short questions about many rows, Haiku costs the least.</small>
          </div>
        ) : (
          <>
            <Field
              label="Address"
              type="url"
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              placeholder="http://host.docker.internal:11434/v1"
              hint="Of a service that works like OpenAI's chat completions. This example is for Ollama on this computer."
              required
            />
            <Field
              label="Model"
              value={chosen}
              onChange={(e) => setChosen(e.target.value)}
              placeholder="qwen3:14b"
              hint="Its name, exactly as the service writes it."
              required
            />
          </>
        )}
        <Field
          label="Name in LakeDojo"
          name="name"
          value={name ?? shortName(used)}
          onChange={(e) => setName(e.target.value)}
          maxLength={100}
          autoComplete="off"
          hint="What people write in ai_query. Letters, digits, dots and dashes."
          required
        />
        <Field
          key={service}
          label={hasKey ? "New API key (optional)" : claude ? "Claude API key" : "API key (optional)"}
          name="key"
          type="password"
          autoComplete="off"
          hint={
            hasKey
              ? "LakeDojo has a key for this service already. Leave this empty to use it."
              : claude
                ? "Create one in the Claude Console, at platform.claude.com."
                : "Most services need one. A model on your own computer doesn't."
          }
          required={claude && !hasKey}
        />
        <p className="notice">
          <strong>{to} gets what people ask</strong>, with the values from tables that they put in the question. Everyone
          who can sign in to LakeDojo can use this model, and its account pays for it.
          {!claude &&
            address.startsWith("http://") &&
            " This address has no encryption, so only use it inside your own network."}
        </p>
      </Form>
    </Dialog>
  );
}
