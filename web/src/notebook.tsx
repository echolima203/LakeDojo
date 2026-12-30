import type { SQLNamespace } from "@codemirror/lang-sql";
import {
  ArrowDown,
  ArrowUp,
  Check,
  CopyPlus,
  Download,
  Pencil,
  Play,
  Plus,
  RotateCcw,
  Square,
  Star,
  Trash2,
  UserRoundPlus,
  X,
} from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { AccessDialog } from "./access";
import { useBeside, WIDE } from "./beside";
import { api, linkHere, messageOf, type User } from "./api";
import { SAVE_TEXT, useAutosave } from "./autosave";
import type { AskedNotebook, Decision, NotebookActions, Proposal } from "./chat";
import { CodeDiff, CodeEditor, type Editor } from "./code-editor";
import { type SavedItem, useData } from "./data";
import { follow } from "./follow";
import { SafeMarkdown } from "./markdown";
import { type Output, OutputView } from "./output";
import { chartProblem, type ChartSettings, pickColumns, sameChart } from "./chart-data";
import { CHARTS } from "./chart-view";
import { formatSeconds } from "./results";
import { NotebookShifu } from "./shifu";
import { SaveDialog } from "./sql";
import { useTables } from "./tables";
import { ErrorText, ShifuFace } from "./ui";
import { VersionsButton } from "./versions";
import { ItemPath } from "./workspace";

type Cell = {
  id: string;
  type: "sql" | "python" | "rust" | "text";
  source: string;
  name: string;
  /** How its table is shown. Left out for a table. */
  chart?: ChartSettings;
};

type Event =
  Output | { type: "started" } | { type: "clear" } | { type: "end"; status: CellResult["status"]; seconds: number };

type CellResult = { status: "running" | "done" | "failed" | "stopped"; seconds?: number; outputs: Output[] };

type Results = { cells: Record<string, CellResult>; running: { id: string; cell: string } | null };

const TYPES = { sql: "SQL", python: "Python", rust: "Rust", text: "Text" };

export default function NotebookPage({ user }: { user: User }) {
  const { id = "" } = useParams();
  const { data: item, error, reload } = useData<SavedItem>(`/items/${id}`);
  const results = useData<Results>(`/notebooks/${id}/results`);
  if (item && results.data)
    return (
      <Notebook
        key={`${id} ${item.version}`}
        opened={item}
        before={results.data}
        user={user}
        onRestored={() => {
          results.reload();
          reload();
        }}
      />
    );
  return <ErrorText>{error ?? results.error}</ErrorText>;
}

const newCell = (type: Cell["type"], cells: Cell[]): Cell => ({
  id: [...crypto.getRandomValues(new Uint8Array(6))].map((byte) => byte.toString(16).padStart(2, "0")).join(""),
  type,
  source: "",
  name: type === "sql" ? freeName(cells) : "",
});

/** df, then df2, df3 and so on. */
function freeName(cells: Cell[]): string {
  const taken = new Set(cells.map((cell) => cell.name));
  for (let n = 1; ; n++) {
    const name = n === 1 ? "df" : `df${n}`;
    if (!taken.has(name)) return name;
  }
}

/** Puts something after the first of these ids that is there, or at the top when there are none. */
function place<T extends { id: string }>(all: T[], made: T, after: string[]): T[] {
  if (all.some((other) => other.id === made.id)) return all;
  const before = after.find((id) => all.some((other) => other.id === id));
  const at = before ? all.findIndex((other) => other.id === before) + 1 : after.length ? all.length : 0;
  return all.toSpliced(at, 0, made);
}

/** The last things that were accepted or rejected here, so that they don't come back. */
const REMEMBERED = 200;

const asCell = ({ cell, language, source, name, chart }: Proposal): Cell => ({
  id: cell,
  type: language,
  source,
  name,
  chart,
});

function addEvent(outputs: Output[], event: Exclude<Event, { type: "end" }>): Output[] {
  if (event.type === "clear") return [];
  if (event.type === "started") return outputs;
  const last = outputs.at(-1);
  if (event.type === "text" && last?.type === "text")
    return [...outputs.slice(0, -1), { type: "text", text: last.text + event.text }];
  return [...outputs, event];
}

function Notebook({
  opened,
  before,
  user,
  onRestored,
}: {
  opened: SavedItem;
  before: Results;
  user: User;
  onRestored: () => void;
}) {
  const [item, setItem] = useState<SavedItem>(opened);
  const [cells, setCells] = useState<Cell[]>(() => (JSON.parse(opened.content) as { cells: Cell[] }).cells);
  const [results, setResults] = useState(before.cells);
  const [running, setRunning] = useState(before.running);
  const [queue, setQueue] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [added, setAdded] = useState<string>();
  const [dialog, setDialog] = useState<"share" | "copy">();
  const { open: asking, show: setAsking } = useBeside();
  const [selected, setSelected] = useState<string>();
  const [shown, setShown] = useState<{ cell: string }>();
  const [request, setRequest] = useState<string>();
  /** What Shifu suggests and nobody has accepted or rejected yet. At most one for each cell. */
  const [open, setOpen] = useState<Proposal[]>([]);
  const { tables, reload: reloadTables } = useTables();
  const navigate = useNavigate();
  const canChange = item.access !== "read";
  const content = JSON.stringify({ cells });

  const { saveState, save } = useAutosave(opened, content, canChange, setError);

  /** The cells whose result is from before their last change, and who changed them. */
  const [old, setOld] = useState<Record<string, "person" | "shifu">>({});

  // Running
  async function watch(run: { id: string; cell: string }): Promise<CellResult["status"]> {
    setRunning(run);
    setOld((all) => without(all, run.cell));
    setResults((all) => ({ ...all, [run.cell]: { status: "running", outputs: [] } }));
    const result: CellResult = { status: "running", outputs: [] };
    try {
      await follow<Event>(`/notebooks/runs/${run.id}`, (events) => {
        for (const event of events) {
          if (event.type === "end") {
            result.status = event.status;
            result.seconds = event.seconds;
          } else result.outputs = addEvent(result.outputs, event);
        }
        const now = { ...result };
        setResults((all) => ({ ...all, [run.cell]: now }));
      });
      if (result.status === "running")
        throw new Error("The connection to this cell was lost. Open the notebook again.");
    } catch (e) {
      result.status = "failed";
      fail(run.cell, messageOf(e));
    }
    setRunning(null);
    return result.status;
  }

  const fail = (cell: string, text: string) =>
    setResults((all) => ({ ...all, [cell]: { status: "failed", outputs: [{ type: "error", text }] } }));

  async function runCells(list: Cell[], agreed = 0) {
    if (running) return;
    setQueue(list.map((cell) => cell.id));
    for (const cell of list) {
      setQueue((waiting) => waiting.filter((id) => id !== cell.id));
      let status: CellResult["status"] = "failed";
      try {
        const { type, source, name } = cell;
        const { id } = await api<{ id: string }>(`/notebooks/${item.id}/cells/${cell.id}/run`, "POST", {
          type,
          source,
          name,
          for_rust: cells.some((cell) => cell.type === "rust"),
          agreed,
        });
        status = await watch({ id, cell: cell.id });
        if (type === "sql" && /^\s*(create|drop)/i.test(source)) reloadTables();
      } catch (e) {
        fail(cell.id, messageOf(e));
      }
      if (status !== "done") break;
    }
    setQueue([]);
  }

  // A cell that was still running when the page was opened.
  useEffect(() => {
    if (before.running) watch(before.running);
  }, []);

  async function downloadFile() {
    if (canChange && saveState !== "saved") await save();
    const link = document.createElement("a");
    link.href = linkHere(`/api/items/${item.id}/file`);
    link.download = "";
    link.click();
  }

  const stop = () => running && api(`/notebooks/runs/${running.id}/stop`, "POST").catch(() => {});

  async function restart() {
    setError("");
    try {
      await api(`/notebooks/${item.id}/restart`, "POST");
    } catch (e) {
      setError(messageOf(e));
    }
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

  // Changing cells
  function change(id: string, part: Partial<Cell>, by: "person" | "shifu" = "person") {
    const before = cells.find((cell) => cell.id === id);
    const isNew = (["type", "source"] as const).some((name) => part[name] !== undefined && part[name] !== before?.[name]);
    if (isNew && results[id]) setOld((all) => ({ ...all, [id]: all[id] === "shifu" ? "shifu" : by }));
    setCells((all) => all.map((cell) => (cell.id === id ? { ...cell, ...part } : cell)));
  }

  function add(type: Cell["type"], at: number) {
    const cell = newCell(type, cells);
    setAdded(cell.id);
    setCells(cells.toSpliced(at, 0, cell));
  }

  function move(at: number, by: 1 | -1) {
    const cell = cells[at];
    setCells(cells.toSpliced(at, 1).toSpliced(at + by, 0, cell));
  }

  // Shifu
  const editors = useRef(new Map<string, Editor>());
  const replaced = useRef(new Map<string, Omit<Cell, "id">>()); // what a cell held before a proposal was accepted

  const answer = useRef(0); // the one that the open suggestions come from
  const decidedKey = `shifu-decided-${item.id}`;
  // Before step 47 only the ids were kept, without what the person chose.
  const decided = useRef(
    new Map<string, Decision | "">(
      (JSON.parse(localStorage.getItem(decidedKey) ?? "[]") as (string | [string, Decision])[]).map((one) =>
        typeof one === "string" ? [one, ""] : one,
      ),
    ),
  );

  function openShifu(show: boolean) {
    setAsking(show);
    if (!show) setRequest(undefined);
  }

  function suggest(proposal: Proposal, from: number, live: boolean) {
    // An answer is read again from its start when the chat is opened while Shifu writes.
    if (decided.current.has(proposal.id) || actions.accepted(proposal)) return;
    const isFirst = answer.current !== from;
    answer.current = from;
    setOpen((all) => [...(isFirst ? [] : all.filter((other) => other.cell !== proposal.cell)), proposal]);
    if (isFirst && live && matchMedia(WIDE).matches) setShown({ cell: proposal.cell });
  }

  function decide({ id }: Proposal, how: Decision) {
    decided.current.delete(id); // so that the newest is the last
    decided.current.set(id, how);
    localStorage.setItem(decidedKey, JSON.stringify([...decided.current].slice(-REMEMBERED)));
    setOpen((all) => all.filter((other) => other.id !== id));
  }

  function setContents(id: string, contents: Omit<Cell, "id">) {
    const editor = editors.current.get(id);
    change(id, contents, "shifu");
    editor?.replaceAll(contents.source);
  }

  function showCell(cell: string) {
    if (!matchMedia(WIDE).matches) setAsking(false);
    setSelected(cell);
    setShown({ cell });
  }
  useEffect(() => {
    if (shown) document.getElementById(`cell-${shown.cell}`)?.scrollIntoView({ block: "center" });
  }, [shown]);

  function accept(proposal: Proposal) {
    const { id, cell, after } = proposal;
    decide(proposal, "accepted");
    if (after) setCells((all) => place(all, asCell(proposal), after));
    else {
      const before = cells.find((other) => other.id === cell);
      if (!before) return;
      const { type, source, name, chart } = before;
      replaced.current.set(id, { type, source, name, chart });
      setContents(cell, changed(before, proposal));
    }
    setSelected(cell);
  }

  /** A cell as it is with a proposal. It keeps the name that the person gave to its result. */
  function changed(before: Cell, { language: type, source, name, chart }: Proposal): Cell {
    if (type === before.type) return { ...before, source, chart: chart ?? before.chart };
    const isTaken = cells.some((cell) => cell.id !== before.id && cell.name === name);
    return { ...before, type, source, chart, name: type !== "sql" ? "" : !name || isTaken ? freeName(cells) : name };
  }

  function acceptAndRun(proposal: Proposal) {
    accept(proposal);
    const before = cells.find((cell) => cell.id === proposal.cell);
    runCells([before ? changed(before, proposal) : asCell(proposal)]);
  }

  function askToFix(cell: string) {
    setSelected(cell);
    setRequest(`Fix the error in cell ${actions.numberOf(cell)}`);
    openShifu(true);
  }

  const actions: NotebookActions = {
    numberOf: (id) => cells.findIndex((cell) => cell.id === id) + 1 || undefined,
    accepted: ({ cell, after, language, source, chart }) =>
      cells.some(
        (c) =>
          c.id === cell &&
          (after !== null ||
            (c.type === language && c.source === source && (!chart || sameChart(chart, c.chart)))),
      ),
    decision: ({ id }) => decided.current.get(id) || undefined,
    accept,
    undo: (proposal) => {
      const before = replaced.current.get(proposal.id);
      if (!before) return;
      return () => {
        setContents(proposal.cell, before);
        decide(proposal, "undone");
      };
    },
    show: showCell,
    suggest,
    isOpen: ({ id }) => open.some((proposal) => proposal.id === id),
    reject: (proposal) => decide(proposal, "rejected"),
    reopen: (proposal) => {
      setOpen((all) => [...all.filter((other) => other.cell !== proposal.cell), proposal]);
      showCell(proposal.cell);
    },
  };

  // The cells, with the suggested new ones in between.
  const items = open.reduce<{ id: string; made?: Proposal }[]>(
    (all, proposal) => (proposal.after ? place(all, { id: proposal.cell, made: proposal }, proposal.after) : all),
    cells.map(({ id }) => ({ id })),
  );
  const openHere = open.filter((proposal) => proposal.after || cells.some((cell) => cell.id === proposal.cell));

  const askedNotebook = (): AskedNotebook => ({
    selected,
    cells: cells.map((cell) => {
      const failed = old[cell.id] === "shifu" ? "" : errorOf(results[cell.id]);
      const source = failed ? sourceOf(cell) : undefined;
      const again = source
        ? `\n${source.name} is the result of cell ${numberOf(source.id)}. Python doesn't have it now: that cell has to run first. The code of this cell can be right.`
        : "";
      return { ...cell, error: (failed + again).slice(-5_000), result: stateOf(cell, results[cell.id], old[cell.id]) };
    }),
    decided: Object.fromEntries([...decided.current].filter((one): one is [string, Decision] => !!one[1])),
  });

  const numberOf = (id: string) => cells.findIndex((cell) => cell.id === id) + 1;

  /** The SQL cell whose result this Python cell misses, because it did not run or Python was restarted. */
  function sourceOf(cell: Cell): Cell | undefined {
    if (cell.type !== "python") return;
    const missing = /NameError: name '(\w+)' is not defined/.exec(errorOf(results[cell.id]))?.[1];
    return missing ? cells.find((other) => other.type === "sql" && other.name === missing) : undefined;
  }

  /** What helps against an error without asking anyone. */
  function repairOf(cell: Cell): { text: string; run: () => void } | undefined {
    if (results[cell.id]?.status !== "failed" || old[cell.id]) return;
    const source = sourceOf(cell);
    if (source)
      return { text: `Run cell ${numberOf(source.id)} and then this one`, run: () => runCells([source, cell]) };
    if (cell.type === "python" && looksLikeSql(cell.source) && /(Syntax|Indentation)Error/.test(errorOf(results[cell.id])))
      return {
        text: "This is SQL. Change the cell to SQL and run it",
        run: () => {
          const sql: Cell = { ...cell, type: "sql", name: freeName(cells) };
          change(cell.id, sql);
          runCells([sql]);
        },
      };
  }

  const runnable = cells.filter((cell) => cell.type !== "text" && cell.source.trim());

  return (
    <div className="notebook">
      <ItemPath item={item} />
      <div className="title-row notebook-bar">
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
          <span className="muted" role="status">
            {!canChange
              ? `By ${item.owner}. Your changes are not saved.`
              : SAVE_TEXT[saveState]}
          </span>
        </div>
        <div className="buttons">
          <button className="icon" title="Save a copy" aria-label="Save a copy" onClick={() => setDialog("copy")}>
            <CopyPlus size={18} />
          </button>
          <VersionsButton
            item={item}
            content={content}
            canChange={canChange}
            before={save}
            onRestored={onRestored}
          />
          <button
            className="icon"
            title="Download as a Jupyter notebook (.ipynb), without results"
            aria-label="Download as a Jupyter notebook"
            onClick={downloadFile}
          >
            <Download size={18} />
          </button>
          <button
            className="icon"
            title="Restart Python and Rust, and forget their variables"
            aria-label="Restart Python and Rust"
            disabled={!!running}
            onClick={restart}
          >
            <RotateCcw size={18} />
          </button>
          {item.access === "manage" && user.role !== "viewer" && (
            <button onClick={() => setDialog("share")}>
              <UserRoundPlus size={18} /> Share
            </button>
          )}
          {running ? (
            <button className="primary" onClick={stop}>
              <Square size={16} fill="currentColor" /> Stop
            </button>
          ) : (
            <button className="primary" disabled={runnable.length === 0} onClick={() => runCells(runnable)}>
              <Play size={16} fill="currentColor" /> Run all
            </button>
          )}
        </div>
      </div>
      <ErrorText>{error}</ErrorText>
      {openHere.length > 1 && (
        <div className="card suggestions" role="group" aria-label="All suggestions">
          <span>Shifu suggests {openHere.length} changes</span>
          <button onClick={() => openHere.forEach(accept)}>
            <Check size={16} /> Accept all
          </button>
          <button onClick={() => openHere.forEach((proposal) => decide(proposal, "rejected"))}>
            <X size={16} /> Reject all
          </button>
        </div>
      )}

      {items.map(({ id, made }) => {
        const buttons = (proposal: Proposal) => (
          <Decide
            blocked={!!running}
            onAccept={() => accept(proposal)}
            onRun={proposal.language === "text" ? undefined : () => acceptAndRun(proposal)}
            onReject={() => decide(proposal, "rejected")}
          />
        );
        if (made)
          return (
            <section key={id} id={`cell-${id}`} className="card cell suggested" aria-label="Suggested cell">
              <div className="cell-head">
                <b>New {made.language === "text" ? "text" : TYPES[made.language]} cell</b>
                {made.chart && <span className="muted">Shown as: {CHARTS[made.chart.type].name}</span>}
                {made.name && <span className="muted">Result as {made.name}</span>}
                {buttons(made)}
              </div>
              <CodeDiff after={made.source} language={made.language} />
            </section>
          );
        const i = cells.findIndex((cell) => cell.id === id);
        const cell = cells[i];
        const suggested = open.find((proposal) => proposal.cell === id);
        return (
          <div
            key={cell.id}
            id={`cell-${cell.id}`}
            className={asking && selected === cell.id ? "selected" : undefined}
            onFocusCapture={() => setSelected(cell.id)}
            onPointerDownCapture={() => setSelected(cell.id)}
          >
            <AddCell onAdd={(type) => add(type, i)} />
            <CellView
              cell={cell}
              number={i + 1}
              result={results[cell.id]}
              tables={tables}
              isNew={cell.id === added}
              suggestion={
                suggested && (
                  <div className="suggested">
                    <div className="cell-head">
                      <b>
                        {suggested.language === cell.type
                          ? "Shifu suggests this change"
                          : `Shifu suggests to change this from ${TYPES[cell.type]} to ${TYPES[suggested.language]}`}
                      </b>
                      {suggested.chart && (
                        <span className="muted">Shown as: {CHARTS[suggested.chart.type].name}</span>
                      )}
                      {buttons(suggested)}
                    </div>
                    <CodeDiff before={cell.source} after={suggested.source} language={suggested.language} />
                  </div>
                )
              }
              old={old[cell.id]}
              repair={repairOf(cell)}
              onFix={old[cell.id] === "shifu" ? undefined : () => askToFix(cell.id)}
              waiting={queue.includes(cell.id)}
              running={running?.cell === cell.id}
              blocked={!!running}
              onChange={(part) => change(cell.id, part)}
              onType={(type) =>
                change(cell.id, { type, name: type === "sql" ? freeName(cells) : "", chart: undefined })
              }
              onRun={() => runCells([cell])}
              onAgree={(questions) => runCells([cell], questions)}
              onStop={stop}
              onSave={save}
              onEditor={(editor) => (editor ? editors.current.set(cell.id, editor) : editors.current.delete(cell.id))}
              onAsk={() => {
                openShifu(true);
                document.querySelector<HTMLElement>(".shifu-panel textarea")?.focus();
              }}
            >
              <button
                className="icon"
                title="Move up"
                aria-label="Move up"
                disabled={i === 0}
                onClick={() => move(i, -1)}
              >
                <ArrowUp size={16} />
              </button>
              <button
                className="icon"
                title="Move down"
                aria-label="Move down"
                disabled={i === cells.length - 1}
                onClick={() => move(i, 1)}
              >
                <ArrowDown size={16} />
              </button>
              <button
                className="icon"
                title="Delete cell"
                aria-label="Delete cell"
                disabled={running?.cell === cell.id}
                onClick={() => {
                  if (!cell.source.trim() || confirm("Delete this cell?")) setCells(cells.toSpliced(i, 1));
                }}
              >
                <Trash2 size={16} />
              </button>
            </CellView>
          </div>
        );
      })}
      <AddCell always onAdd={(type) => add(type, cells.length)} />

      {asking && (
        <NotebookShifu
          chatKey={`shifu-chat-${user.id}-${item.id}`}
          place={{ path: `/notebooks/${item.id}`, name: item.name }}
          notebook={askedNotebook}
          actions={actions}
          request={request}
          onRequestSent={() => setRequest(undefined)}
          onClose={() => openShifu(false)}
        />
      )}
      {dialog === "copy" && (
        <SaveDialog
          kind="notebook"
          name={`${item.name} (copy)`}
          content={content}
          onDone={(saved) => {
            setDialog(undefined);
            if (saved) navigate(`/notebooks/${saved.id}`);
          }}
        />
      )}
      {dialog === "share" && (
        <AccessDialog
          name={item.name}
          path={`/items/${item.id}/access`}
          note={() =>
            "Sharing gives people the cells, not your results. They run it themselves, with their own access to the tables."
          }
          onDone={() => setDialog(undefined)}
        />
      )}
      {!canChange && (
        <p className="muted note">
          To keep your changes, save a copy. All your notebooks are in <Link to="/notebooks">Notebooks</Link>.
        </p>
      )}
    </div>
  );
}

/** The end of it, which is the part that matters most. */
const errorOf = (result?: CellResult) =>
  (result?.outputs ?? [])
    .flatMap((output) => (output.type === "error" ? [output.text] : []))
    .join("\n")
    .slice(-5_000);

const looksLikeSql = (source: string) => /^\s*(select|with\s+\w+\s+as|from\s+\w+\.)\b/i.test(source);

function without<T>(all: Record<string, T>, id: string): Record<string, T> {
  const { [id]: _, ...others } = all;
  return others;
}

/** For Shifu: whether a cell ran and which columns came out, without the values. */
function stateOf(cell: Cell, result?: CellResult, old?: "person" | "shifu"): string {
  if (cell.type === "text") return "";
  if (!result) return "It has not run yet.";
  if (result.status === "running") return "It is running now.";
  if (old) return "It was changed after it ran, and has not run since. The person sees no result of this code yet.";
  if (result.status !== "done") return result.status === "stopped" ? "The person stopped it." : "It failed.";
  const shown = result.outputs.flatMap((output) => {
    if (output.type === "image" || output.type === "plotly") return ["a chart"];
    if (output.type !== "sql" && output.type !== "table") return [];
    const { columns, rows } = output;
    if (!columns.length) return [];
    const names = columns.map(({ name, type }) => `${name} (${type})`).join(", ");
    const problem = cell.chart && rows.length ? chartProblem(cell.chart.type, pickColumns(columns, cell.chart)) : undefined;
    return [
      `a table with ${output.row_count ?? rows.length} rows and the columns ${names}`,
      ...(problem ? [`but no chart, because: ${problem.replace(/\.$/, "")}`] : cell.chart ? [`shown as ${cell.chart.type}`] : []),
    ];
  });
  return `It ran without an error.${shown.length ? ` The person sees ${shown.join(", ")}.` : ""}`.slice(0, 5_000);
}

function AddCell({ always, onAdd }: { always?: boolean; onAdd: (type: Cell["type"]) => void }) {
  return (
    <div className={always ? "add-cell always" : "add-cell"} role="group" aria-label="Add a cell here">
      {(Object.keys(TYPES) as Cell["type"][]).map((type) => (
        <button key={type} onClick={() => onAdd(type)}>
          <Plus size={14} /> {TYPES[type]}
        </button>
      ))}
    </div>
  );
}

function Decide({
  blocked,
  onAccept,
  onRun,
  onReject,
}: {
  blocked: boolean;
  onAccept: () => void;
  onRun?: () => void;
  onReject: () => void;
}) {
  return (
    <div className="decide">
      {onRun && (
        <button className="primary" disabled={blocked} onClick={onRun}>
          <Play size={14} fill="currentColor" /> Accept and run
        </button>
      )}
      <button className={onRun ? undefined : "primary"} onClick={onAccept}>
        <Check size={16} /> Accept
      </button>
      <button onClick={onReject}>
        <X size={16} /> Reject
      </button>
    </div>
  );
}

function CellView({
  cell,
  number,
  suggestion,
  old,
  repair,
  onFix,
  result,
  tables,
  isNew,
  waiting,
  running,
  blocked,
  onChange,
  onType,
  onRun,
  onAgree,
  onStop,
  onSave,
  onEditor,
  onAsk,
  children,
}: {
  cell: Cell;
  number: number;
  /** Shown in place of the contents, until it is accepted or rejected. */
  suggestion: ReactNode;
  /** Who changed the cell after it ran. */
  old?: "person" | "shifu";
  /** What helps against its error. */
  repair?: { text: string; run: () => void };
  /** Left out when the error is about code that is gone. */
  onFix?: () => void;
  result?: CellResult;
  tables: SQLNamespace;
  isNew: boolean;
  waiting: boolean;
  running: boolean;
  blocked: boolean;
  onChange: (part: Partial<Cell>) => void;
  onType: (type: Cell["type"]) => void;
  onRun: () => void;
  /** Runs it again, with a yes to so many questions for an AI model. */
  onAgree: (questions: number) => void;
  onStop: () => void;
  onSave: () => void;
  onEditor: (editor: Editor | null) => void;
  onAsk: () => void;
  children: ReactNode;
}) {
  const editor = useRef<Editor>(null);
  const [editing, setEditing] = useState(isNew);
  const typeChoice = (
    <select
      className="cell-type"
      aria-label="Type of this cell"
      title="Type of this cell"
      value={cell.type}
      disabled={running || waiting || !!suggestion}
      onChange={(e) => {
        const type = e.target.value as Cell["type"];
        setEditing(type === "text");
        onType(type);
      }}
    >
      {(Object.keys(TYPES) as Cell["type"][]).map((type) => (
        <option key={type} value={type}>
          {TYPES[type]}
        </option>
      ))}
    </select>
  );

  const blockedSites = !!result?.outputs.some((output) => output.type === "blocked");
  const waitsForYes = !!result?.outputs.some((output) => output.type === "agree");
  if (cell.type === "text")
    return (
      <section className="card cell text-cell" aria-label="Text cell">
        {suggestion ? (
          suggestion
        ) : editing ? (
          <textarea
            aria-label="Text"
            autoFocus
            rows={Math.max(3, cell.source.split("\n").length)}
            value={cell.source}
            placeholder="Write here. # makes a heading, **bold**, - a list."
            onChange={(e) => onChange({ source: e.target.value })}
            onKeyDown={(e) => {
              if (e.key === "Escape" || (e.key === "Enter" && (e.shiftKey || e.ctrlKey || e.metaKey))) {
                e.preventDefault();
                setEditing(false);
              }
            }}
          />
        ) : (
          <div className="text" onDoubleClick={() => setEditing(true)}>
            {cell.source.trim() ? <SafeMarkdown>{cell.source}</SafeMarkdown> : <p className="muted">Empty text cell</p>}
          </div>
        )}
        <div className="cell-tools" hidden={!!suggestion}>
          <span className="cell-number muted">{number}</span>
          {typeChoice}
          {editing ? (
            <button onClick={() => setEditing(false)}>Done</button>
          ) : (
            <button className="icon" title="Edit" aria-label="Edit text" onClick={() => setEditing(true)}>
              <Pencil size={16} />
            </button>
          )}
          {children}
        </div>
      </section>
    );

  return (
    <section className="card cell" aria-label={`${TYPES[cell.type]} cell`}>
      <div className="cell-head">
        {running ? (
          <button className="icon" title="Stop" aria-label="Stop this cell" onClick={onStop}>
            <Square size={16} fill="currentColor" />
          </button>
        ) : (
          <button
            className="icon"
            title="Run this cell (Shift + Enter)"
            aria-label="Run this cell"
            disabled={blocked || !!suggestion || !cell.source.trim()}
            onClick={onRun}
          >
            <Play size={16} fill="currentColor" />
          </button>
        )}
        <span className="cell-number muted">{number}</span>
        {typeChoice}
        {cell.type === "sql" && (
          <label className="result-name muted" title="The name of this result in Python and Rust">
            Result as
            <input
              value={cell.name}
              maxLength={60}
              size={Math.max(6, cell.name.length)}
              autoComplete="off"
              spellCheck={false}
              onChange={(e) => onChange({ name: e.target.value.replace(/^[^A-Za-z]+|[^A-Za-z0-9_]/g, "") })}
            />
          </label>
        )}
        <div className="cell-tools">
          <button className="icon" title="Ask Shifu" aria-label="Ask Shifu about this cell" onClick={onAsk}>
            <ShifuFace />
          </button>
          {children}
        </div>
      </div>
      {suggestion}
      <div hidden={!!suggestion}>
        <CodeEditor
          key={cell.type}
          ref={(made: Editor | null) => {
            editor.current = made;
            onEditor(made);
          }}
          grow
          autoFocus={isNew}
          initial={cell.source}
          language={cell.type}
          tables={tables}
          onChange={(source) => onChange({ source })}
          onRun={() => {
            editor.current?.toRun(); // closes the suggestions
            if (!blocked && cell.source.trim()) onRun();
          }}
          onSave={onSave}
        />
      </div>
      {(result || waiting) && (
        <div className="cell-result">
          {!waiting &&
            old !== "shifu" &&
            result?.outputs.map((output, i) => (
              <OutputView
                key={i}
                output={output}
                name={cell.name || "result"}
                folded={blockedSites}
                chart={cell.chart ?? undefined}
                onChart={(chart) => onChange({ chart })}
                onAgree={blocked || old ? undefined : onAgree}
              />
            ))}
          {!waiting && !suggestion && repair && (
            <button className="ask-fix" disabled={blocked} onClick={repair.run}>
              <Play size={14} fill="currentColor" /> {repair.text}
            </button>
          )}
          {!waiting && !suggestion && onFix && result?.status === "failed" && !blockedSites && !waitsForYes && (
            <button className="ask-fix" onClick={onFix}>
              <ShifuFace /> Ask Shifu to fix this
            </button>
          )}
          <p className="muted cell-status" role="status">
            {waiting ? (
              "Waiting…"
            ) : old === "shifu" ? (
              "The cell has changed. Run it to see its result."
            ) : (
              result && <CellStatus {...result} rust={cell.type === "rust"} />
            )}
            {!waiting && old === "person" && ". The cell has changed since."}
          </p>
        </div>
      )}
    </section>
  );
}

function CellStatus({ status, seconds, outputs, rust }: CellResult & { rust: boolean }) {
  if (outputs.some((output) => output.type === "agree")) return "Waiting for your yes";
  if (status === "running") return rust ? "Running… The first Rust cell can take half a minute." : "Running…";
  const time = seconds === undefined ? "" : formatSeconds(seconds);
  return `${{ done: "Done", failed: "Failed", stopped: "Stopped" }[status]}${time && `, ${time}`}`;
}
