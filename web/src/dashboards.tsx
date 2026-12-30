import {
  ArrowDown,
  ArrowUp,
  ChartColumn,
  Download,
  Hash,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  SlidersHorizontal,
  Star,
  Table2,
  Trash2,
  UserRoundPlus,
} from "lucide-react";
import { type ComponentType, useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { api, messageOf, type User } from "./api";
import { DataTable } from "./catalog";
import { chartOf, type ChartSettings, type ChartType, formatCell, isNumber } from "./chart-data";
import { ChartPickers, CHARTS, ChartView, ColumnPicker, isChart } from "./chart-view";
import { CodeEditor, type Editor } from "./code-editor";
import { MailButton, ShareDashboard } from "./dashboard-share";
import { type Column, type Folder, type Item, type SavedItem, suggestName, useData } from "./data";
import { ItemIcon } from "./item-icon";
import { download, type Result } from "./results";
import { SaveDialog } from "./sql";
import { ConnectedTableTree, TableTree, useTables } from "./tables";
import { Dialog, ErrorText, Field, Form } from "./ui";
import { FieldChooser } from "./widget-fields";
import { VersionsButton } from "./versions";
import { type Choice, missing, settingsOf, sqlOf, titleOf } from "./widget-sql";
import { FolderField, ItemPath } from "./workspace";

type Widget = Omit<ChartSettings, "type"> & {
  id: string;
  type: "table" | "counter" | ChartType;
  title: string;
  sql: string;
  width: "third" | "half" | "full";
  /** What was chosen, when LakeDojo wrote the SQL. It only counts while the SQL is still that. */
  choice?: Choice | null;
};
type Filter = {
  name: string;
  label: string;
  type: "choice" | "text" | "dates";
  sql: string;
  preset: "" | "7" | "30" | "90" | "month" | "year";
};
type Content = { widgets: Widget[]; filters: Filter[] };
type Values = Record<string, string | null>;
type Shown = Pick<Result, "columns" | "rows" | "more"> & {
  status: "done" | "failed" | "stopped";
  error: string | null;
  saved_at?: string | null;
};

const TYPES: Record<Widget["type"], { name: string; icon: ComponentType<{ size?: number }> }> = {
  ...CHARTS,
  counter: { name: "Counter", icon: Hash },
  table: { name: "Table", icon: Table2 },
};
const WIDTHS: Record<Widget["width"], string> = { third: "One third", half: "Half", full: "Full" };
const PRESETS: Record<Filter["preset"], string> = {
  "": "All time",
  "7": "Last 7 days",
  "30": "Last 30 days",
  "90": "Last 90 days",
  month: "This month",
  year: "This year",
};

/** Fills in what may be left out, such as in a dashboard that a program made. */
function read(content: string): Content {
  const { widgets = [], filters = [] } = JSON.parse(content) as Partial<Content>;
  return {
    widgets: widgets.map((widget) => ({ ...chartOf(widget.type as ChartType), ...{ width: "half" }, ...widget })),
    filters: filters.map((filter) => ({ ...{ sql: "", preset: "" }, ...filter })),
  };
}

const newId = () => [...crypto.getRandomValues(new Uint8Array(8))].map((b) => b.toString(16).padStart(2, "0")).join("");

// Filters

const day = (date: Date) =>
  [date.getFullYear(), date.getMonth() + 1, date.getDate()].map((n) => String(n).padStart(2, "0")).join("-");

/** The first and the last day. A side that is open gets a day far away, so that BETWEEN always works. */
function period(value: string): [string, string] {
  const today = new Date();
  const before = (days: number) => day(new Date(today.getFullYear(), today.getMonth(), today.getDate() - days));
  if (/^\d+$/.test(value)) return [before(Number(value) - 1), day(today)];
  if (value === "month") return [day(new Date(today.getFullYear(), today.getMonth(), 1)), day(today)];
  if (value === "year") return [`${today.getFullYear()}-01-01`, day(today)];
  const [from, to] = value.split("..");
  return [from || "0001-01-01", to || "9999-12-31"];
}

/** What the filters give to the SQL. */
function valuesOf(filters: Filter[], chosen: (filter: Filter) => string): Values {
  const values: Values = {};
  for (const filter of filters) {
    if (filter.type === "dates") {
      [values[`${filter.name}_from`], values[`${filter.name}_to`]] = period(chosen(filter));
    } else {
      values[filter.name] = chosen(filter) || null;
    }
  }
  return values;
}

/** Only the values that this SQL uses, so that other filters don't load it again. */
const used = (sql: string, values: Values): Values =>
  Object.fromEntries(Object.entries(values).filter(([name]) => new RegExp(`\\$${name}(?![A-Za-z0-9_])`).test(sql)));

/** SQL that makes a query follow this filter. */
const condition = ({ name, type }: Filter) =>
  type === "dates"
    ? `your_date::DATE BETWEEN $${name}_from AND $${name}_to`
    : type === "choice"
      ? `($${name} IS NULL OR your_column = $${name})`
      : `($${name} IS NULL OR your_column ILIKE '%' || $${name} || '%')`;

// The list

export function DashboardsPage() {
  const { data: items, error } = useData<Item[]>("/items");
  const [creating, setCreating] = useState(false);
  const dashboards = (items ?? [])
    .filter((item) => item.kind === "dashboard")
    .sort((a, b) => (b.opened_at ?? "").localeCompare(a.opened_at ?? ""));
  const newButton = (
    <button className="primary" onClick={() => setCreating(true)}>
      <Plus size={18} /> New dashboard
    </button>
  );
  return (
    <>
      {items && dashboards.length === 0 ? (
        <section className="empty">
          <ChartColumn size={36} />
          <h1>Dashboards</h1>
          <p>Show your numbers as counters, charts and tables on one page, and share it with others.</p>
          {newButton}
        </section>
      ) : (
        <>
          <div className="title-row">
            <h1>Dashboards</h1>
            {newButton}
          </div>
          <ErrorText>{error}</ErrorText>
          {dashboards.length > 0 && (
            <ul className="card list">
              {dashboards.map((item) => (
                <li key={item.id}>
                  <ItemIcon kind="dashboard" />
                  <span className="grow">
                    <Link to={`/dashboards/${item.id}`}>{item.name}</Link>
                    <small className="muted">
                      {item.access === "manage" ? (item.shared ? "Shared · " : "") : `By ${item.owner} · `}
                      Changed {new Date(item.updated_at).toLocaleDateString()}
                    </small>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {creating && <NewDashboard onCancel={() => setCreating(false)} />}
    </>
  );
}

function NewDashboard({ onCancel }: { onCancel: () => void }) {
  const folders = useData<Folder[]>("/folders");
  const navigate = useNavigate();
  return (
    <Dialog title="New dashboard" onClose={onCancel}>
      <Form
        submit="Create"
        onCancel={onCancel}
        action={async (values) => {
          const made = await api<SavedItem>("/items", "POST", {
            kind: "dashboard",
            name: values.name,
            content: JSON.stringify({ widgets: [], filters: [] }),
            folder_id: values.folder ? Number(values.folder) : null,
          });
          navigate(`/dashboards/${made.id}`);
        }}
      >
        <Field label="Name" name="name" maxLength={200} autoComplete="off" autoFocus required />
        <FolderField folders={folders.data ?? []} />
      </Form>
    </Dialog>
  );
}

// One dashboard

export default function DashboardPage({ user }: { user: User }) {
  const { id } = useParams();
  const { data, error, reload } = useData<SavedItem>(`/items/${id}`);
  if (data) return <Dashboard key={`${id} ${data.version}`} opened={data} user={user} onRestored={reload} />;
  return (
    <>
      <ErrorText>{error}</ErrorText>
      {error && (
        <p className="note">
          <Link to="/dashboards">Go to your dashboards</Link>
        </p>
      )}
    </>
  );
}

type Open =
  | { what: "share" | "copy" }
  | { what: "widget"; widget?: Widget }
  | { what: "filter"; filter?: Filter }
  | { what: "delete-widget"; widget: Widget }
  | { what: "delete-filter"; filter: Filter };

function Dashboard({ opened, user, onRestored }: { opened: SavedItem; user: User; onRestored: () => void }) {
  const [item, setItem] = useState(opened);
  const { widgets, filters } = read(item.content);
  const canChange = item.access !== "read";
  const [editing, setEditing] = useState(canChange && widgets.length === 0);
  const [open, setOpen] = useState<Open>();
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  // Counts how often the person asked for new numbers.
  const [turn, setTurn] = useState(0);
  const [times, setTimes] = useState<Record<string, string>>({});
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();

  const chosen = (filter: Filter) => params.get(filter.name) ?? filter.preset;
  const values = valuesOf(filters, chosen);
  const choose = (filter: Filter, value: string) =>
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        if (value === filter.preset) next.delete(filter.name);
        else next.set(filter.name, value);
        return next;
      },
      { replace: true },
    );

  /** Every change is saved at once. */
  async function save(change: Partial<Content>) {
    setSaving(true);
    try {
      const content = JSON.stringify({ widgets, filters, ...change });
      setItem(await api<SavedItem>(`/items/${item.id}`, "PATCH", { version: item.version, content }));
      setError("");
    } finally {
      setSaving(false);
    }
  }
  const saveNow = (change: Partial<Content>) => save(change).catch((e) => setError(messageOf(e)));

  function move(index: number, by: number) {
    const next = [...widgets];
    const [moved] = next.splice(index, 1);
    next.splice(index + by, 0, moved);
    saveNow({ widgets: next });
  }

  async function star() {
    const favorite = !item.favorite;
    try {
      await api(`/items/${item.id}/favorite`, "PUT", { favorite });
      setItem({ ...item, favorite });
    } catch (e) {
      setError(messageOf(e));
    }
  }

  const loaded = useCallback((widget: string, time: string) => setTimes((old) => ({ ...old, [widget]: time })), []);
  const oldest = widgets
    .map((widget) => times[widget.id])
    .filter(Boolean)
    .sort((a, b) => new Date(a).getTime() - new Date(b).getTime())[0];

  return (
    <div className="wide">
      <ItemPath item={item} />
      <div className="title-row">
        <div className="sql-name">
          <h1>{item.name}</h1>
          <button
            className="icon"
            aria-pressed={item.favorite}
            aria-label="Favorite"
            title={item.favorite ? "Remove from favorites" : "Add to favorites"}
            onClick={star}
          >
            <Star size={18} fill={item.favorite ? "currentColor" : "none"} />
          </button>
          {item.access !== "manage" && <span className="muted">By {item.owner}</span>}
        </div>
        <div className="buttons">
          {widgets.length > 0 && (
            <button onClick={() => setTurn(turn + 1)} title="Run all queries again">
              <RefreshCw size={18} /> Refresh
            </button>
          )}
          <VersionsButton
            item={item}
            content={item.content}
            canChange={canChange}
            onRestored={onRestored}
          />
          <MailButton item={item} user={user} />
          {item.access === "manage" && user.role !== "viewer" && (
            <button onClick={() => setOpen({ what: "share" })}>
              <UserRoundPlus size={18} /> Share
            </button>
          )}
          {!canChange && <button onClick={() => setOpen({ what: "copy" })}>Save a copy</button>}
          {editing && (
            <>
              <button onClick={() => setOpen({ what: "filter" })} disabled={saving}>
                <SlidersHorizontal size={18} /> Add filter
              </button>
              <button onClick={() => setOpen({ what: "widget" })} disabled={saving}>
                <Plus size={18} /> Add widget
              </button>
            </>
          )}
          {canChange && (
            <button className={editing ? "primary" : undefined} onClick={() => setEditing(!editing)}>
              {editing ? (
                "Done"
              ) : (
                <>
                  <Pencil size={18} /> Edit
                </>
              )}
            </button>
          )}
        </div>
      </div>
      <ErrorText>{error}</ErrorText>
      {filters.length > 0 && (
        <div className="filters" role="group" aria-label="Filters">
          {filters.map((filter) => (
            <div key={filter.name} className="filter-box">
              <FilterField
                dashboard={item.id}
                filter={filter}
                value={chosen(filter)}
                turn={turn}
                onChange={(value) => choose(filter, value)}
              />
              {editing && (
                <>
                  <button
                    className="icon"
                    title="Change this filter"
                    aria-label={`Change the filter ${filter.label}`}
                    onClick={() => setOpen({ what: "filter", filter })}
                  >
                    <Pencil size={16} />
                  </button>
                  <button
                    className="icon"
                    title="Remove this filter"
                    aria-label={`Remove the filter ${filter.label}`}
                    onClick={() => setOpen({ what: "delete-filter", filter })}
                  >
                    <Trash2 size={16} />
                  </button>
                </>
              )}
            </div>
          ))}
        </div>
      )}
      {oldest && widgets.length > 0 && (
        <p className="muted data-time">
          Numbers from {new Date(oldest).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}. They
          are kept for up to an hour.
        </p>
      )}
      {widgets.length === 0 ? (
        <section className="empty">
          <ChartColumn size={36} />
          <h2>This dashboard is empty</h2>
          <p>
            {canChange
              ? "A widget is a counter, a chart or a table, made by a SQL query."
              : "Its owner hasn't added anything yet."}
          </p>
          {canChange && (
            <button className="primary" onClick={() => setOpen({ what: "widget" })}>
              <Plus size={18} /> Add widget
            </button>
          )}
        </section>
      ) : (
        <div className="widgets">
          {widgets.map((widget, i) => (
            <WidgetCard key={widget.id} dashboard={item.id} widget={widget} values={values} turn={turn} onLoaded={loaded}>
              {editing && (
                <>
                  <button
                    className="icon"
                    title="Move earlier"
                    aria-label={`Move ${widget.title} earlier`}
                    disabled={i === 0 || saving}
                    onClick={() => move(i, -1)}
                  >
                    <ArrowUp size={16} />
                  </button>
                  <button
                    className="icon"
                    title="Move later"
                    aria-label={`Move ${widget.title} later`}
                    disabled={i === widgets.length - 1 || saving}
                    onClick={() => move(i, 1)}
                  >
                    <ArrowDown size={16} />
                  </button>
                  <button
                    className="icon"
                    title="Change"
                    aria-label={`Change ${widget.title}`}
                    onClick={() => setOpen({ what: "widget", widget })}
                  >
                    <Pencil size={16} />
                  </button>
                  <button
                    className="icon"
                    title="Remove"
                    aria-label={`Remove ${widget.title}`}
                    onClick={() => setOpen({ what: "delete-widget", widget })}
                  >
                    <Trash2 size={16} />
                  </button>
                </>
              )}
            </WidgetCard>
          ))}
        </div>
      )}

      {open?.what === "widget" && (
        <WidgetDialog
          widget={open.widget}
          filters={filters}
          values={values}
          onCancel={() => setOpen(undefined)}
          save={async (widget) => {
            await save({
              widgets: open.widget ? widgets.map((w) => (w.id === widget.id ? widget : w)) : [...widgets, widget],
            });
            setOpen(undefined);
          }}
        />
      )}
      {open?.what === "filter" && (
        <FilterDialog
          filter={open.filter}
          taken={filters.filter((f) => f !== open.filter).map((f) => f.name)}
          onCancel={() => setOpen(undefined)}
          save={async (filter) => {
            const before = open.filter?.name;
            await save({ filters: before ? filters.map((f) => (f.name === before ? filter : f)) : [...filters, filter] });
            setOpen(undefined);
          }}
        />
      )}
      {(open?.what === "delete-widget" || open?.what === "delete-filter") && (
        <Dialog
          title={`Remove ${open.what === "delete-widget" ? open.widget.title : `the filter ${open.filter.label}`}?`}
          onClose={() => setOpen(undefined)}
        >
          <Form
            submit="Remove"
            onCancel={() => setOpen(undefined)}
            action={async () => {
              if (open.what === "delete-widget") await save({ widgets: widgets.filter((w) => w.id !== open.widget.id) });
              else await save({ filters: filters.filter((f) => f.name !== open.filter.name) });
              setOpen(undefined);
            }}
          >
            <p>
              {open.what === "delete-widget"
                ? "The tables don't change. Earlier versions still have it."
                : `Widgets with $${open.filter.name} in their SQL will stop working until you change them.`}
            </p>
          </Form>
        </Dialog>
      )}
      {open?.what === "share" && (
        <ShareDashboard item={item} onDone={() => setOpen(undefined)} />
      )}
      {open?.what === "copy" && (
        <SaveDialog
          kind="dashboard"
          name={`${item.name} (copy)`}
          content={item.content}
          onDone={(saved) => {
            setOpen(undefined);
            if (saved) navigate(`/dashboards/${saved.id}`);
          }}
        />
      )}
    </div>
  );
}

/** What the server answers for a widget or a filter. The last answer stays while a new one loads. */
function useResult(dashboard: number, wanted: { widget?: string; filter?: string }, sql: string, values: Values, turn: number) {
  const [result, setResult] = useState<Shown>();
  const [loading, setLoading] = useState(true);
  const done = useRef(turn);
  const key = JSON.stringify([wanted, sql, used(sql, values)]);
  useEffect(() => {
    if (!sql.trim()) return;
    let current = true;
    setLoading(true);
    const refresh = done.current !== turn;
    api<Shown>(`/dashboards/${dashboard}/results`, "POST", { ...wanted, values: used(sql, values), refresh })
      .catch((e): Shown => ({ status: "failed", error: messageOf(e), columns: [], rows: [], more: false }))
      .then((answer) => {
        if (!current) return;
        done.current = turn;
        setResult(answer);
        setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [dashboard, key, turn]);
  return { result, loading };
}

function WidgetCard({
  dashboard,
  widget,
  values,
  turn,
  onLoaded,
  children,
}: {
  dashboard: number;
  widget: Widget;
  values: Values;
  turn: number;
  onLoaded: (id: string, time: string) => void;
  children: React.ReactNode;
}) {
  const { result, loading } = useResult(dashboard, { widget: widget.id }, widget.sql, values, turn);
  const [asTable, setAsTable] = useState(false);
  const chart = isChart(widget.type);
  useEffect(() => {
    if (result?.saved_at) onLoaded(widget.id, result.saved_at);
  }, [result, onLoaded, widget.id]);
  return (
    <section className={`card widget ${widget.width}`} aria-label={widget.title} aria-busy={loading}>
      <header>
        <h2>{widget.title}</h2>
        {chart && !!result?.rows.length && (
          <button
            className="icon quiet"
            aria-pressed={asTable}
            title={asTable ? "Show as a chart" : "Show as a table"}
            aria-label={`Show ${widget.title} as a table`}
            onClick={() => setAsTable(!asTable)}
          >
            <Table2 size={16} />
          </button>
        )}
        {widget.type !== "counter" && !!result?.rows.length && (
          <button
            className="icon quiet"
            title="Download as CSV"
            aria-label={`Download ${widget.title}`}
            onClick={() => download(result, widget.title)}
          >
            <Download size={16} />
          </button>
        )}
        {children}
      </header>
      <div className={loading ? "widget-body loading" : "widget-body"}>
        {result ? <WidgetView widget={asTable ? { ...widget, type: "table" } : widget} result={result} /> : null}
        {!result && <p className="muted">Loading…</p>}
      </div>
    </section>
  );
}

/** 0.1 + 0.2 is 0.30000000000000004 for a computer, but not for people. The download has it all. */
const tidy = (value: string | null, column: Column) =>
  value !== null && column.type === "decimal number" && value.length > 12 && Number.isFinite(Number(value))
    ? String(Number(Number(value).toPrecision(12)))
    : value;

function WidgetView({ widget, result }: { widget: Omit<Widget, "id" | "width" | "sql">; result: Shown }) {
  const { type } = widget;
  const { columns, rows } = result;
  if (result.status !== "done") return <p className="error widget-error">{result.error}</p>;
  if (widget.type === "counter") {
    const column = columns.find((c) => c.name === widget.y[0]) ?? columns.find(isNumber) ?? columns[0];
    return <p className="counter">{formatCell(rows[0]?.[columns.indexOf(column)] ?? null, column)}</p>;
  }
  if (rows.length === 0) return <p className="muted">Nothing found.</p>;
  if (widget.type === "table")
    return (
      <>
        <DataTable columns={columns} rows={rows.map((row) => row.map((value, i) => tidy(value, columns[i])))} />
        {result.more && <p className="muted">First 1,000 rows</p>}
      </>
    );
  return isChart(type) && <ChartView chart={{ ...widget, type }} result={result} title={widget.title} />;
}

function FilterField({
  dashboard,
  filter,
  value,
  turn,
  onChange,
}: {
  dashboard: number;
  filter: Filter;
  value: string;
  turn: number;
  onChange: (value: string) => void;
}) {
  const { result } = useResult(dashboard, { filter: filter.name }, filter.type === "choice" ? filter.sql : "", {}, turn);
  if (filter.type === "text")
    return (
      <label>
        {filter.label}
        <input
          // A new key follows a change from outside, such as the browser's Back button.
          key={value}
          type="search"
          defaultValue={value}
          placeholder="All"
          maxLength={200}
          onBlur={(event) => event.target.value !== value && onChange(event.target.value)}
          onKeyDown={(event) => event.key === "Enter" && onChange(event.currentTarget.value)}
        />
      </label>
    );
  if (filter.type === "dates") {
    const own = value.includes("..");
    const [from, to] = own ? value.split("..") : ["", ""];
    return (
      <>
        <label>
          {filter.label}
          <select
            value={own ? "own" : value}
            onChange={(event) =>
              onChange(
                event.target.value === "own"
                  ? period(value === "" ? "30" : value).join("..")
                  : event.target.value,
              )
            }
          >
            {Object.entries(PRESETS)
              .sort(([a], [b]) => Number(a !== "") - Number(b !== ""))
              .map(([key, name]) => (
                <option key={key} value={key}>
                  {name}
                </option>
              ))}
            <option value="own">Choose dates</option>
          </select>
        </label>
        {own && (
          <>
            <label>
              From
              <input type="date" value={from} max={to} onChange={(e) => onChange(`${e.target.value}..${to}`)} />
            </label>
            <label>
              To
              <input type="date" value={to} min={from} onChange={(e) => onChange(`${from}..${e.target.value}`)} />
            </label>
          </>
        )}
      </>
    );
  }
  const options = [...new Set((result?.rows ?? []).map((row) => row[0]).filter((v) => v !== null && v !== ""))];
  return (
    <label>
      {filter.label}
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">All</option>
        {value && !options.includes(value) && <option>{value}</option>}
        {options.map((option) => (
          <option key={option}>{option}</option>
        ))}
      </select>
      {result?.status === "failed" && <small className="error">{result.error}</small>}
    </label>
  );
}

// Making widgets and filters

function WidgetDialog({
  widget,
  filters,
  values,
  save,
  onCancel,
}: {
  widget?: Widget;
  filters: Filter[];
  values: Values;
  save: (widget: Widget) => Promise<void>;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState<Widget>(
    widget ?? { ...chartOf("bar"), id: newId(), title: "", sql: "", width: "half" },
  );
  const [result, setResult] = useState<Shown>();
  const [running, setRunning] = useState(false);
  const editor = useRef<Editor>(null);
  const allTables = useTables();
  const { tree, tables, loadColumns, connected, loadConnectedColumns } = allTables;
  const items = useData<Item[]>("/items");
  const queries = (items.data ?? []).filter((item) => item.kind === "query");
  const change = (part: Partial<Widget>) => setDraft((old) => ({ ...old, ...part }));
  const byFields = !!widget?.choice && !missing(widget.type, widget.choice) && sqlOf(widget.type, widget.choice) === widget.sql;
  const [way, setWay] = useState<"fields" | "sql">(!widget || byFields ? "fields" : "sql");
  const [choice, setChoice] = useState(() => {
    if (!byFields || !widget?.choice) return undefined;
    // A filter can be deleted since.
    const here = widget.choice.filters.filter((one) => filters.some((f) => f.name === one.name && f.type === one.type));
    return { ...widget.choice, filters: here };
  });
  const problem = way === "fields" ? missing(draft.type, choice) : undefined;
  const chosen = way === "fields" && choice && !problem ? sqlOf(draft.type, choice) : "";
  const latest = useRef("");

  async function run(sql: string) {
    latest.current = sql;
    setRunning(true);
    const found = await api<Shown>("/runs", "POST", { id: newId() + newId(), sql, values: used(sql, values) }).catch(
      (e): Shown => ({ status: "failed", error: messageOf(e), columns: [], rows: [], more: false }),
    );
    // Something else can be chosen since.
    if (latest.current !== sql) return;
    setResult(found);
    setRunning(false);
  }
  const runEditor = () => !running && run(editor.current!.toRun());
  // A connected database can be slow or cost money, so there the person says when.
  const waits = way === "fields" && choice?.table.length === 3 && latest.current !== chosen;
  useEffect(() => {
    if (way !== "fields") return;
    if (!chosen) {
      latest.current = "";
      setRunning(false);
      return setResult(undefined);
    }
    if (choice!.table.length === 3 && !(widget && chosen === widget.sql && !latest.current)) return setResult(undefined);
    const timer = setTimeout(() => run(chosen), 300);
    return () => clearTimeout(timer);
  }, [way, chosen]);
  useEffect(() => {
    if (widget && way === "sql") run(widget.sql);
  }, []);

  function writeSql() {
    // It goes on with what was chosen.
    if (chosen && choice) change({ sql: chosen, ...settingsOf(draft.type, choice) });
    setWay("sql");
  }

  const columns = result?.status === "done" ? result.columns : [];
  const known = (name: string) => !columns.length || columns.some((column) => column.name === name);
  const { type } = draft;
  const numbers = columns.filter(isNumber);
  const shown = way === "fields" && choice ? { ...draft, ...settingsOf(type, choice) } : draft;

  return (
    <Dialog title={widget ? "Change widget" : "Add widget"} onClose={onCancel}>
      <Form
        submit="Save"
        onCancel={onCancel}
        action={async ({ title }) => {
          if (way === "fields") {
            if (problem || !choice) throw new Error(problem);
            return save({
              ...draft,
              ...settingsOf(draft.type, choice),
              title: title || titleOf(draft.type, choice),
              sql: chosen,
              choice,
            });
          }
          if (!draft.sql.trim()) throw new Error("Write a query first.");
          // Columns that are gone from the query would stay hidden in the choice.
          await save({
            ...draft,
            choice: null,
            title,
            x: known(draft.x) ? draft.x : "",
            y: draft.y.filter(known),
            split: known(draft.split) ? draft.split : "",
            lat: known(draft.lat) ? draft.lat : "",
            lon: known(draft.lon) ? draft.lon : "",
          });
        }}
      >
        <div className="widget-form">
          <div className="widget-query">
            <div className="kinds" role="group" aria-label="Kind of widget">
              {Object.entries(TYPES).map(([type, { name, icon: Icon }]) => (
                <button
                  key={type}
                  type="button"
                  aria-pressed={draft.type === type}
                  onClick={() => change({ type: type as Widget["type"] })}
                >
                  <Icon size={16} /> {name}
                </button>
              ))}
            </div>
            <div className="pair">
              <Field
                label="Title"
                name="title"
                defaultValue={draft.title}
                placeholder={way === "fields" ? titleOf(draft.type, choice) : undefined}
                maxLength={200}
                autoComplete="off"
                required={way === "sql"}
              />
              <label className="field">
                <b>Width</b>
                <select value={draft.width} onChange={(e) => change({ width: e.target.value as Widget["width"] })}>
                  {Object.entries(WIDTHS).map(([value, name]) => (
                    <option key={value} value={value}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="switch">
              <button type="button" aria-pressed={way === "fields"} onClick={() => setWay("fields")}>
                Choose fields
              </button>
              <button type="button" aria-pressed={way === "sql"} onClick={writeSql}>
                Write SQL
              </button>
            </div>
            {way === "fields" ? (
              <FieldChooser type={type} choice={choice} filters={filters} tables={allTables} onChange={setChoice} />
            ) : (
              <>
                <div className="title-row">
                  <b>SQL</b>
                  <div className="buttons">
                    {queries.length > 0 && (
                      <select
                        aria-label="Copy a saved query"
                        value=""
                        onChange={async (event) => {
                          const query = await api<SavedItem>(`/items/${event.target.value}`).catch(() => undefined);
                          if (query) editor.current?.replaceAll(query.content);
                        }}
                      >
                        <option value="" disabled>
                          Copy a saved query
                        </option>
                        {queries.map((query) => (
                          <option key={query.id} value={query.id}>
                            {query.name}
                          </option>
                        ))}
                      </select>
                    )}
                    <button type="button" onClick={runEditor} disabled={running} title="Ctrl or ⌘ + Enter">
                      <Play size={16} fill="currentColor" /> {running ? "Running…" : "Run"}
                    </button>
                  </div>
                </div>
                <CodeEditor
                  ref={editor}
                  initial={draft.sql}
                  tables={tables}
                  onChange={(sql) => change({ sql })}
                  onRun={runEditor}
                  onSave={() => {}}
                />
                {filters.length > 0 && (
                  <p className="muted filter-hints">
                    Use a filter:{" "}
                    {filters.map((filter) => (
                      <button
                        key={filter.name}
                        type="button"
                        className="link"
                        title={condition(filter)}
                        onClick={() => editor.current?.insert(condition(filter))}
                      >
                        {filter.label}
                      </button>
                    ))}
                  </p>
                )}
                <details className="widget-tables">
                  <summary>Your tables</summary>
                  <TableTree tree={tree} onOpen={loadColumns} onPick={(name) => editor.current?.insert(name)} />
                  <ConnectedTableTree
                    connected={connected}
                    onOpen={loadConnectedColumns}
                    onPick={(name) => editor.current?.insert(name)}
                  />
                </details>
              </>
            )}
          </div>
          <div className="widget-preview">
            {way === "sql" && columns.length > 0 && isChart(type) && (
              <ChartPickers chart={{ ...draft, type }} columns={columns} onChange={change} />
            )}
            {way === "sql" && columns.length > 0 && type === "counter" && (
              <div className="pickers">
                <ColumnPicker
                  label="Number"
                  value={draft.y.find(known) ?? (numbers[0] ?? columns[0]).name}
                  names={columns.map((c) => c.name)}
                  onChange={(name) => change({ y: [name] })}
                />
              </div>
            )}
            {way === "fields" && type === "map" && chosen && !choice?.lat && (
              <label className="choice">
                <input
                  type="checkbox"
                  checked={!!draft.labels}
                  onChange={(event) => change({ labels: event.target.checked })}
                />
                Write the values on the map
              </label>
            )}
            {result ? (
              <WidgetView key={`${shown.type}${shown.split}${shown.lat}`} widget={shown} result={result} />
            ) : (
              <p className="muted">
                {running
                  ? "Running…"
                  : way === "sql"
                    ? "Run the query to see the widget here."
                    : (problem ?? (waits ? "" : "Running…"))}
              </p>
            )}
            {waits && chosen && !running && (
              <div>
                <button type="button" onClick={() => run(chosen)}>
                  <Play size={16} fill="currentColor" /> Show it
                </button>
                <p className="muted">
                  This asks {choice!.table[0]} for the columns that you chose. The dashboard does that too, each time it
                  gets new data.
                </p>
              </div>
            )}
          </div>
        </div>
      </Form>
    </Dialog>
  );
}

const FILTER_TYPES: Record<Filter["type"], string> = {
  choice: "A list to choose from",
  dates: "A period",
  text: "Text to search for",
};

function FilterDialog({
  filter,
  taken,
  save,
  onCancel,
}: {
  filter?: Filter;
  taken: string[];
  save: (filter: Filter) => Promise<void>;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState<Filter>(filter ?? { name: "", label: "", type: "choice", sql: "", preset: "" });
  // Widgets use the name, so it stays when the label changes later.
  const name = filter?.name ?? suggestName(draft.label || "filter").slice(0, 30);
  return (
    <Dialog title={filter ? "Change filter" : "Add filter"} onClose={onCancel}>
      <Form
        submit="Save"
        onCancel={onCancel}
        action={async () => {
          if (taken.includes(name)) throw new Error("There is already a filter with this name.");
          if (draft.type === "choice" && !draft.sql.trim()) throw new Error("Write the query for the list.");
          await save({ ...draft, name, preset: draft.type === "dates" ? draft.preset : "" });
        }}
      >
        <Field
          label="Label"
          value={draft.label}
          onChange={(event) => setDraft({ ...draft, label: event.target.value })}
          placeholder="City"
          maxLength={60}
          autoComplete="off"
          autoFocus
          required
        />
        <label className="field">
          <b>Kind</b>
          <select
            value={draft.type}
            onChange={(event) => setDraft({ ...draft, type: event.target.value as Filter["type"] })}
          >
            {Object.entries(FILTER_TYPES).map(([type, text]) => (
              <option key={type} value={type}>
                {text}
              </option>
            ))}
          </select>
        </label>
        {draft.type === "choice" && (
          <label className="field">
            <b>Query for the list</b>
            <textarea
              rows={3}
              spellCheck={false}
              value={draft.sql}
              onChange={(event) => setDraft({ ...draft, sql: event.target.value })}
              placeholder="SELECT DISTINCT city FROM sales.orders ORDER BY city"
            />
          </label>
        )}
        {draft.type === "dates" && (
          <label className="field">
            <b>At the start</b>
            <select
              value={draft.preset}
              onChange={(event) => setDraft({ ...draft, preset: event.target.value as Filter["preset"] })}
            >
              {Object.entries(PRESETS)
                .sort(([a], [b]) => Number(a !== "") - Number(b !== ""))
                .map(([key, text]) => (
                  <option key={key} value={key}>
                    {text}
                  </option>
                ))}
            </select>
          </label>
        )}
        <p className="muted">
          A widget follows this filter when its SQL has a condition such as{" "}
          <code>{condition({ ...draft, name })}</code>
        </p>
      </Form>
    </Dialog>
  );
}
