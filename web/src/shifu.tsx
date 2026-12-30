import { BadgeCheck, BookOpen, Maximize2, Plus, Settings, Table2, Trash2, X } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { Link, NavLink, useNavigate, useParams } from "react-router";
import { api, type User } from "./api";
import type { AppActions, AskedApp } from "./app-files";
import type { FileRules } from "./attach";
import { type AskedNotebook, Chat, type Code, type NotebookActions, type Place, type SavedChat, type TableName } from "./chat";
import { useBeside } from "./beside";
import { useData } from "./data";
import { useTables } from "./tables";
import { DeleteDialog, Dialog, ErrorText, Field, Form, ShifuFace } from "./ui";

type Status = FileRules & { ready: boolean; approves: boolean; model: string };

type ChatName = { id: number; title: string; updated_at: string };

type ShifuSettings = {
  service: "claude" | "other";
  other: { address: string | null; model: string | null; has_key: boolean; images: boolean };
  key_ends_with: string | null;
  model: string;
  share_values: boolean;
  files: boolean;
  connected: boolean;
  paid_queries: number | null;
  models: Record<string, string>;
  this_month: { questions: number; cost: number };
};

export { QualityPage } from "./quality";
export { SkillsPage } from "./skills";

export default function ShifuPage({ user }: { user: User }) {
  const { id } = useParams();
  const status = useData<Status>("/shifu/status");
  const chats = useData<ChatName[]>("/shifu/chats");
  const [dialog, setDialog] = useState<"settings" | ChatName>();
  const navigate = useNavigate();
  useEffect(() => chats.reload(), [id]);

  if (!status.data) return <ErrorText>{status.error}</ErrorText>;
  const settings = dialog === "settings" && (
    <SettingsDialog
      onDone={() => {
        setDialog(undefined);
        status.reload();
      }}
    />
  );

  if (!status.data.ready && !chats.data?.length)
    return (
      <section className="empty">
        <img src="/brand/shifu.webp" alt="" width={144} height={144} />
        <h1>Shifu</h1>
        <p>Shifu answers questions about your tables, and helps you write SQL, Python and Rust.</p>
        {user.role === "admin" ? (
          <button className="primary" onClick={() => setDialog("settings")}>
            Set up Shifu
          </button>
        ) : (
          <p className="muted">It is not set up yet. An admin can do that on this page.</p>
        )}
        {settings}
      </section>
    );

  return (
    <div className="shifu wide">
      <aside aria-label="Chats">
        <Link to="/shifu" className="button">
          <Plus size={18} /> New chat
        </Link>
        <ul>
          {chats.data?.map((chat) => (
            <li key={chat.id}>
              <NavLink to={`/shifu/${chat.id}`}>{chat.title}</NavLink>
              <button
                className="icon"
                title="Delete chat"
                aria-label={`Delete ${chat.title}`}
                onClick={() => setDialog(chat)}
              >
                <Trash2 size={16} />
              </button>
            </li>
          ))}
        </ul>
      </aside>
      <div>
        <div className="title-row">
          <h1 className="with-shifu">
            <img src="/brand/shifu.webp" alt="" width={56} height={56} /> Shifu
          </h1>
          <div className="buttons">
            <Link to="/shifu/skills" className="button">
              <BookOpen size={18} /> Instructions, skills and memory
            </Link>
            {user.role === "admin" && (
              <Link to="/shifu/quality" className="button">
                <BadgeCheck size={18} /> Quality
              </Link>
            )}
            {user.role === "admin" && (
              <button className="icon" title="Settings" aria-label="Settings" onClick={() => setDialog("settings")}>
                <Settings size={18} />
              </button>
            )}
          </div>
        </div>
        {status.data.ready ? (
          id ? (
            <SavedChatView key={id} id={id} status={status.data} />
          ) : (
            <ChatWithTables status={status.data} />
          )
        ) : (
          <p className="muted">Shifu is turned off. An admin can turn it on again in its settings.</p>
        )}
      </div>
      {settings}
      {dialog && dialog !== "settings" && (
        <DeleteDialog
          what={dialog.title}
          path={`/shifu/chats/${dialog.id}`}
          onDone={(deleted) => {
            setDialog(undefined);
            if (!deleted) return;
            if (id === String(dialog.id)) navigate("/shifu");
            chats.reload();
          }}
        />
      )}
    </div>
  );
}

/** Says where an answer is, when it is not in the chat that is open here. */
function OtherAnswer({ chat }: { chat?: number }) {
  const { waiting, setWaiting, show } = useBeside();
  if (!waiting || waiting.chat === chat) return null;
  return (
    <div className="card other-answer" role="status">
      <span>
        {waiting.ready ? "Your answer is ready in " : "Shifu is still answering in "}
        <Link to={waiting.path} state={{ shifu: true }} onClick={() => show(true)}>
          {waiting.place}
        </Link>
        .
      </span>
      {waiting.ready && (
        <button className="icon" title="Hide this" aria-label="Hide this" onClick={() => setWaiting(undefined)}>
          <X size={16} />
        </button>
      )}
    </div>
  );
}

function SavedChatView({ id, status }: { id: string; status: Status }) {
  const { data, error } = useData<SavedChat>(`/shifu/chats/${id}`);
  return data ? <ChatWithTables saved={data} status={status} /> : <ErrorText>{error}</ErrorText>;
}

function ChatWithTables({ saved, status }: { saved?: SavedChat; status: Status }) {
  const [tables, setTables] = useState<TableName[]>(saved?.tables ?? []);
  const [choosing, setChoosing] = useState(false);
  const navigate = useNavigate();
  return (
    <>
      <button className="table-choice" onClick={() => setChoosing(true)}>
        <Table2 size={16} />
        {tables.length === 0
          ? "All tables you can use"
          : tables.length <= 3
            ? tables.map((table) => table.join(".")).join(", ")
            : `${tables.length} tables`}
      </button>
      <OtherAnswer chat={saved?.id} />
      <Chat
        place={{ path: saved ? `/shifu/${saved.id}` : "/shifu", name: "a chat of Shifu" }}
        draft={`chat-${saved?.id ?? "new"}`}
        saved={saved}
        tables={tables}
        rules={status}
        placeholder="Which products sold best last month?"
        note={`Check the SQL before you rely on an answer. ${sees(status).replace("It", who(status))}`}
        onStarted={(id) => navigate(`/shifu/${id}`, { replace: true })}
        onlyHere
      />
      {choosing && (
        <TablesDialog
          chosen={tables}
          onDone={(chosen) => {
            setChoosing(false);
            if (chosen) setTables(chosen);
          }}
        />
      )}
    </>
  );
}

/** Who answers, and where that is when it is not Claude. */
const who = (status: Status) =>
  status.sent_to === "Anthropic" ? status.model : `${status.model} (${status.sent_to})`;

const sees = (status: Status) =>
  status.share_values
    ? "It sees table and column names, and the first rows of each result."
    : "It sees table and column names, but not the values in the results.";

const SHOWN_TABLES = 300;

function TablesDialog({ chosen, onDone }: { chosen: TableName[]; onDone: (chosen?: TableName[]) => void }) {
  const { tree, connected } = useTables();
  const [now, setNow] = useState(chosen);
  const [text, setText] = useState("");
  const all = [
    ...(tree ?? []).flatMap(({ schema, tables }) => tables.map((t): TableName => [schema, t.name])),
    ...connected.flatMap(({ connection, tables }) => (tables ?? []).map((t): TableName => [connection, t.schema, t.name])),
  ];
  const same = (a: TableName) => (b: TableName) => a.join("\n") === b.join("\n");
  const wanted = text.trim().toLowerCase();
  const found = all.filter((table) => table.join(".").toLowerCase().includes(wanted));
  // What is chosen stays in sight, whatever someone looks for.
  const shown = [...now, ...found.filter((table) => !now.some(same(table)))].slice(0, now.length + SHOWN_TABLES);
  return (
    <Dialog title="Tables for this chat" onClose={() => onDone()}>
      <Form submit="Use these" onCancel={() => onDone()} action={async () => onDone(now)}>
        <p className="muted">
          Shifu can only read the tables you choose. Choose none to allow every table you can use.
        </p>
        {all.length > 10 && (
          <input
            type="search"
            className="filter"
            aria-label="Find a table"
            placeholder="Find a table"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        )}
        <div className="choices">
          {shown.map((table) => (
            <label key={table.join(".")} className="choice">
              <input
                type="checkbox"
                checked={now.some(same(table))}
                onChange={(e) => setNow(e.target.checked ? [...now, table] : now.filter((one) => !same(table)(one)))}
              />
              {table.join(".")}
            </label>
          ))}
          {tree && all.length === 0 && <p>There are no tables yet.</p>}
          {found.length > SHOWN_TABLES && <p className="muted">There are more. Write a part of the name.</p>}
        </div>
      </Form>
    </Dialog>
  );
}

function SettingsDialog({ onDone }: { onDone: () => void }) {
  const { data, error } = useData<ShifuSettings>("/shifu/settings");
  const [turningOff, setTurningOff] = useState(false);
  if (turningOff) return <DeleteDialog what="the key and turn Shifu off" path="/shifu/settings/key" onDone={onDone} />;
  return (
    <Dialog title="Shifu settings" onClose={onDone}>
      <ErrorText>{error}</ErrorText>
      {data && <SettingsForm data={data} onDone={onDone} onTurnOff={() => setTurningOff(true)} />}
    </Dialog>
  );
}

function SettingsForm({ data, onDone, onTurnOff }: { data: ShifuSettings; onDone: () => void; onTurnOff: () => void }) {
  const [service, setService] = useState(data.service);
  const [address, setAddress] = useState(data.other.address ?? "");
  const claude = service === "claude";
  const host = /^https?:\/\/([^/]+)/.exec(address.trim())?.[1];
  const to = claude ? "Claude" : "the model";
  const keepsKey = data.other.has_key && address.trim() === data.other.address;
  const isOn = data.service === "claude" ? !!data.key_ends_with : !!data.other.address;
  return (
    <Form
      submit="Save"
      onCancel={onDone}
      action={async (values) => {
        await api("/shifu/settings", "PUT", {
          service,
          api_key: values.api_key || null,
          model: values.model ?? data.model,
          other: claude
            ? null
            : { address, model: values.other_model, key: values.other_key || null, images: values.images === "on" },
          share_values: values.share_values === "on",
          files: values.files === "on",
          connected: values.connected === "on",
          paid_queries: values.paid_queries ? Number(values.paid_queries) : null,
        });
        onDone();
      }}
    >
      <div className="field">
        <label htmlFor="service">AI model</label>
        <select id="service" value={service} onChange={(e) => setService(e.target.value as ShifuSettings["service"])}>
          <option value="claude">Claude, from Anthropic</option>
          <option value="other">Another service, or your own computer</option>
        </select>
      </div>
      {claude ? (
        <>
          <Field
            key="claude"
            label={data.key_ends_with ? "New Claude API key (optional)" : "Claude API key"}
            name="api_key"
            type="password"
            autoComplete="off"
            hint={
              data.key_ends_with
                ? `The current key ends with ${data.key_ends_with}. Leave this empty to keep it.`
                : "Create one in the Claude Console, at platform.claude.com. Anthropic bills its account for every question."
            }
            required={!data.key_ends_with}
          />
          <div className="field">
            <label htmlFor="model">Model</label>
            <select id="model" name="model" defaultValue={data.model}>
              {Object.entries(data.models).map(([id, name]) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </select>
            <small className="muted">Opus gives the best answers. Sonnet and Haiku cost less.</small>
          </div>
        </>
      ) : (
        <>
          <p>
            Shifu was made and tested with Claude. Other models can be good too, but small ones often make mistakes.
          </p>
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
            name="other_model"
            defaultValue={data.other.model ?? ""}
            placeholder="qwen3:14b"
            hint="Its name, exactly as the service writes it. It must be able to use tools."
            required
          />
          <Field
            key="other"
            label={keepsKey ? "New API key (optional)" : "API key (optional)"}
            name="other_key"
            type="password"
            autoComplete="off"
            hint={
              keepsKey
                ? "There is a key already. Leave this empty to keep it."
                : "Most services need one. A model on your own computer doesn't."
            }
          />
          <label className="choice">
            <input type="checkbox" name="images" defaultChecked={data.other.images} />
            <span>This model can see pictures</span>
          </label>
          <p className="notice">
            <strong>{host ? `${host} gets the questions` : "This service gets the questions"}</strong>, with the names of
            tables and columns, code and error messages. Anthropic doesn't get them any more. When a chat goes on, the
            new model also gets what was said before. PDF files don't work here.
            {address.startsWith("http://") && " This address has no encryption, so only use it inside your own network."}
          </p>
        </>
      )}
      <label className="choice">
        <input type="checkbox" name="share_values" defaultChecked={data.share_values} />
        <span>
          Send values from tables to {to}
          <small className="muted">
            Shifu can then say what the results mean. {claude ? "Claude" : "The model"} gets the first 50 rows of each
            result. When this is off, it gets only the names of tables and columns.
          </small>
        </span>
      </label>
      <label className="choice">
        <input type="checkbox" name="files" defaultChecked={data.files} />
        <span>
          Allow files in a question
          <small className="muted">
            People can attach {claude ? "PDF files, images and text, such as code" : "text, such as code, and pictures if the model can see them"}.{" "}
            {claude ? "Claude" : "The model"} gets the whole file.
          </small>
        </span>
      </label>
      <label className="choice">
        <input type="checkbox" name="connected" defaultChecked={data.connected} />
        <span>
          Let Shifu read connected databases
          <small className="muted">
            Only for people who may use the connection. {claude ? "Claude" : "The model"} gets the names of their tables
            and columns, and the first rows of a result only when sending values is on.
          </small>
        </span>
      </label>
      <Field
        label="Paid queries for one answer, at most"
        name="paid_queries"
        type="number"
        min={1}
        max={100}
        defaultValue={data.paid_queries ?? ""}
        hint="For Databricks, Snowflake and BigQuery, where each query costs money. Leave it empty for no limit."
      />
      {isOn && (
        <p className="muted">
          This month: {data.this_month.questions.toLocaleString()} questions, about ${data.this_month.cost.toFixed(2)} for
          Claude. <Link to="/costs">See the costs</Link>
          <button type="button" className="link" onClick={onTurnOff}>
            Turn Shifu off
          </button>
        </p>
      )}
    </Form>
  );
}

/** What someone may want to ask on a page, by its address. */
const QUESTIONS: [RegExp, string[]][] = [
  [/^\/catalog\/[^/]+\/tables\/./, ["Explain this table", "What can I learn from this table?"]],
  [/^\/catalog\/./, ["What is in this schema?"]],
  [/^\/connected\/[^/]+\/tables\/./, ["Explain this table", "What can I learn from this table?"]],
  [/^\/connected\/./, ["What is in this database?"]],
  [/^\/dashboards\/./, ["Explain this dashboard", "What is missing here?"]],
  [/^\/apps$/, ["Make an app for one of my tables"]],
  [/^\/apps\/./, ["Explain this app"]],
  [/^\/jobs\/[^/]+\/runs\/./, ["What happened in this run?"]],
  [/^\/jobs\/./, ["Explain this job"]],
  [/^\/$/, ["What can I do here?", "Which tables do I have?"]],
];

/** Shifu beside any page that is not an editor. */
export function PageShifu({ path, onClose }: { path: string; onClose: () => void }) {
  const status = useData<Status>("/shifu/status");
  return (
    <OngoingChat
      status={status}
      onClose={onClose}
      chat={(ready) => ({
        page: path,
        place: { path, name: "the chat beside your pages" },
        suggestions: QUESTIONS.find(([pages]) => pages.test(path))?.[1] ?? [],
        placeholder: "Ask about this page or your tables",
        note: (
          <>
            {who(ready)} gets the names, SQL and error messages on this page, and an error can quote a value from your
            data. {sees(ready)}
          </>
        ),
      })}
    />
  );
}

/** Shifu beside an editor, to write, explain or fix the code in it. */
export function ShifuPanel({
  code,
  onUseCode,
  ...shared
}: {
  path: string;
  code: () => Code;
  request?: string;
  onRequestSent: () => void;
  onUseCode: (code: string) => void;
  onClose: () => void;
}) {
  const status = useData<Status>("/shifu/status");
  const { language, source, error } = code();
  return (
    <OngoingChat
      status={status}
      onClose={shared.onClose}
      chat={(ready) => ({
        code,
        place: { path: shared.path, name: "the SQL editor" },
        request: shared.request,
        onRequestSent: shared.onRequestSent,
        suggestions: source.trim() ? [...(error ? ["Fix this error"] : []), "Explain this code"] : [],
        placeholder: source.trim() ? "What should change?" : "Describe what you want to see",
        note: (
          <>
            {who(ready)} gets your code and its error message, which can quote a value from your data. {sees(ready)}
          </>
        ),
        onUseCode: (made, text) => {
          if (made === language) onUseCode(text);
        },
      })}
    />
  );
}

type ChatProps = Parameters<typeof Chat>[0];

/** The chat that goes on while the person walks through LakeDojo. */
function OngoingChat({
  status,
  chat: about,
  onClose,
}: {
  status: { data?: Status; error?: string };
  chat: (status: Status) => Omit<ChatProps, "saved" | "draft" | "tables" | "rules" | "onStarted">;
  onClose: () => void;
}) {
  const { chat, setChat } = useBeside();
  return (
    <Panel
      chat={chat}
      status={status}
      onClose={onClose}
      buttons={
        chat && (
          <>
            <NewChat onClick={() => setChat()} />
            <Link to={`/shifu/${chat}`} className="button icon" title="Open the whole chat" aria-label="Open the whole chat">
              <Maximize2 size={16} />
            </Link>
          </>
        )
      }
    >
      {(ready) => {
        const shared = { ...about(ready), draft: "page", rules: ready, tables: [], onStarted: setChat };
        return chat ? <PanelChat key={chat} id={chat} onGone={() => setChat()} {...shared} /> : <Chat {...shared} />;
      }}
    </Panel>
  );
}

const NewChat = ({ onClick }: { onClick: () => void }) => (
  <button className="icon" title="New chat" aria-label="New chat" onClick={onClick}>
    <Plus size={18} />
  </button>
);

function Panel({
  chat,
  status,
  buttons,
  onClose,
  children,
}: {
  /** The one that is open in it. */
  chat?: number;
  status: { data?: Status; error?: string };
  buttons?: ReactNode;
  onClose: () => void;
  children: (status: Status) => ReactNode;
}) {
  const { openedAt } = useBeside();
  const [slides] = useState(() => Date.now() - openedAt < 400);
  return (
    <aside className={slides ? "shifu-panel slides" : "shifu-panel"} aria-label="Shifu">
      <div className="title-row panel-title">
        <h2 className="with-shifu">
          <ShifuFace size={32} /> Shifu
        </h2>
        <div className="buttons">
          {buttons}
          <button className="icon" title="Close" aria-label="Close Shifu" onClick={onClose}>
            <X size={18} />
          </button>
        </div>
      </div>
      <OtherAnswer chat={chat} />
      {!status.data ? (
        <ErrorText>{status.error}</ErrorText>
      ) : status.data.ready ? (
        children(status.data)
      ) : (
        <p className="muted">
          Shifu is not set up yet. An admin can do that on the <Link to="/shifu">Shifu page</Link>.
        </p>
      )}
    </aside>
  );
}

function useOwnChat(key: string) {
  const [chat, setChat] = useState(() => Number(localStorage.getItem(key)) || undefined);
  return [
    chat,
    (id?: number) => {
      if (id) localStorage.setItem(key, String(id));
      else localStorage.removeItem(key);
      setChat(id);
    },
  ] as const;
}

/** Shifu beside the files of an app, to write or fix them. */
export function AppShifu({
  chatKey,
  place,
  app,
  onClose,
  ...rest
}: {
  chatKey: string;
  place: Place;
  app: () => AskedApp;
  actions: AppActions;
  request?: string;
  onRequestSent: () => void;
  onClose: () => void;
}) {
  const status = useData<Status>("/shifu/status");
  const [chat, remember] = useOwnChat(chatKey);
  const { error, open } = app();
  return (
    <Panel
      chat={chat}
      status={status}
      onClose={onClose}
      buttons={chat && <NewChat onClick={() => remember()} />}
    >
      {(ready) => {
        const shared = {
          place,
          page: place.path,
          draft: place.path,
          tables: [],
          rules: ready,
          app,
          appActions: rest.actions,
          suggestions: [...(error ? ["Fix this error"] : []), "Explain this app", ...(open ? [`Explain ${open}`] : [])],
          request: rest.request,
          onRequestSent: rest.onRequestSent,
          placeholder: "What should this app do?",
          note: (
            <>
              With each question, {who(ready)} gets the files of the app and the error shown here, which can quote a
              value from your data. {sees(ready)}
            </>
          ),
          onStarted: remember,
        };
        return chat ? (
          <PanelChat key={chat} id={chat} onGone={() => remember()} {...shared} />
        ) : (
          <Chat {...shared} />
        );
      }}
    </Panel>
  );
}

/** Shifu beside a whole notebook. The chat is still there when the notebook is opened again. */
export function NotebookShifu({
  chatKey,
  place,
  notebook,
  actions,
  request,
  onRequestSent,
  onClose,
}: {
  /** Where the browser remembers which chat belongs to this notebook. */
  chatKey: string;
  place: Place;
  notebook: () => AskedNotebook;
  actions: NotebookActions;
  request?: string;
  onRequestSent: () => void;
  onClose: () => void;
}) {
  const status = useData<Status>("/shifu/status");
  const [chat, remember] = useOwnChat(chatKey);

  const { cells, selected } = notebook();
  const written = cells.filter((cell) => cell.source.trim());
  const at = written.find((cell) => cell.id === selected);
  const broken = at?.error ? at : written.find((cell) => cell.error);
  const suggestions = [
    ...(broken ? [`Fix the error in cell ${actions.numberOf(broken.id)}`] : []),
    ...(at ? [`Explain cell ${actions.numberOf(at.id)}`] : []),
    ...(written.length ? ["Explain this notebook"] : []),
  ];

  return (
    <Panel
      chat={chat}
      status={status}
      onClose={onClose}
      buttons={
        chat && (
          <NewChat onClick={() => remember()} />
        )
      }
    >
      {(ready) => {
        const shared = {
          place,
          draft: place.path,
          tables: [],
          rules: ready,
          notebook,
          actions,
          suggestions,
          request,
          onRequestSent,
          placeholder: "What do you want to do in this notebook?",
          note: (
            <>
              With each question, {who(ready)} gets all the cells and their errors, which can quote a value from your
              data. Of the results in the notebook, it gets the names of the columns and not the values.{" "}
              {ready.share_values && "It sees the first rows of the queries it runs itself."}
            </>
          ),
          onStarted: remember,
        };
        return chat ? (
          <PanelChat key={chat} id={chat} onGone={() => remember()} {...shared} />
        ) : (
          <Chat {...shared} />
        );
      }}
    </Panel>
  );
}

function PanelChat({ id, onGone, ...shared }: { id: number; onGone: () => void } & Omit<ChatProps, "saved">) {
  const { data, error, missing } = useData<SavedChat>(`/shifu/chats/${id}`);
  useEffect(() => {
    if (missing) onGone();
  }, [missing]);
  return data ? <Chat saved={data} {...shared} /> : <ErrorText>{error}</ErrorText>;
}
