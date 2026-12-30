import { BookOpen, Check, ChevronRight, Copy, SendHorizontal, Square, SquareTerminal, Table2 } from "lucide-react";
import { type FormEvent, isValidElement, memo, type ReactNode, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { api, ApiError, messageOf } from "./api";
import type { AppActions, AskedApp, ProposedApp } from "./app-files";
import { AppCard } from "./app-proposal";
import { type FileRules, FileList, type ShifuFile, useFiles } from "./attach";
import { useBeside } from "./beside";
import type { ChartSettings } from "./chart-data";
import { CHARTS, ResultRows } from "./chart-view";
import type { Column } from "./data";
import { follow, soon } from "./follow";
import { SafeMarkdown } from "./markdown";
import { MemoryCard, type ProposedMemory } from "./memory";
import { PresentationCard, type ProposedPresentation } from "./presentation";
import { formatRows } from "./results";
import { RateAnswer, type Rating } from "./quality";
import { type Skill, useSkill } from "./skills";
import { type ProposedChange, TableChangeCard } from "./table-change";
import { ErrorText } from "./ui";

/** The code in the editor that a question is about. */
export type Code = { language: "sql" | "python" | "rust"; source: string; error?: string };

export type CellType = "sql" | "python" | "rust" | "text";

export type Decision = "accepted" | "rejected" | "undone";

/** The notebook that a question is about. */
export type AskedNotebook = {
  cells: { id: string; type: CellType; source: string; name: string; error?: string; result?: string }[];
  selected?: string;
  /** What the person did with proposals, by the id of each. */
  decided?: Record<string, Decision>;
};

/** A new or changed notebook cell. It does nothing until the person accepts it. */
export type Proposal = {
  type: "cell";
  id: string;
  cell: string;
  /** For a new cell: it comes after the first of these that exists. Empty for the top. */
  after: string[] | null;
  /** The cell that changes, or that the new one follows, counted when the question was asked. */
  number: number;
  language: CellType;
  /** The type of the cell that changes, when it gets another one. */
  was?: CellType;
  name: string;
  source: string;
  /** How its result is shown. */
  chart?: ChartSettings;
};

/** What a chat beside a notebook can do with it. */
export type NotebookActions = {
  /** Shows a proposal in the notebook. Those of an earlier answer that are still open make way. */
  suggest: (proposal: Proposal, answer: number, live: boolean) => void;
  isOpen: (proposal: Proposal) => boolean;
  reject: (proposal: Proposal) => void;
  /** Shows a proposal in the notebook again. */
  reopen: (proposal: Proposal) => void;
  /** Where a cell is now, counted from 1. */
  numberOf: (cell: string) => number | undefined;
  /** Whether the notebook is like this proposal now. */
  accepted: (proposal: Proposal) => boolean;
  decision: (proposal: Proposal) => Decision | undefined;
  accept: (proposal: Proposal) => void;
  /** Left out when the earlier contents are not known any more. */
  undo: (proposal: Proposal) => (() => void) | undefined;
  show: (cell: string) => void;
};

/** A schema and a table, with the connection before them for a table of a connected database. */
export type TableName = string[];

type Result = {
  type: "result";
  id: string;
  status: "done" | "failed" | "stopped";
  error: string | null;
  columns: Column[];
  rows: (string | null)[][];
  row_count: number | null;
  more: boolean;
};

type Event =
  | { type: "text" | "error"; text: string }
  | { type: "looked"; tables: string[] }
  | { type: "sql"; id: string; title: string; sql: string; chart?: ChartSettings }
  | { type: "skill"; name: string }
  | Proposal
  | ProposedPresentation
  | ProposedMemory
  | ProposedChange
  | ProposedApp
  | Result;

type Status = "running" | "done" | "failed" | "stopped";

type Asked = Code | { cells: number; selected: number | null } | { page: string };

type Turn = {
  id: number;
  question: string;
  code: Asked | null;
  skill: string | null;
  status: Status;
  events: Event[];
  files: ShifuFile[];
  /** What the person said about the answer. */
  rating?: Rating | null;
};

export type SavedChat = { id: number; title: string; tables: TableName[]; questions: Turn[]; running: string | null };

/** Adds new events. Pieces of text that follow each other become one. */
function add(events: Event[], more: Event[]): Event[] {
  const all = [...events];
  for (const event of more) {
    const last = all.at(-1);
    if (event.type === "text" && last?.type === "text") all[all.length - 1] = { ...last, text: last.text + event.text };
    else all.push(event);
  }
  return all;
}

/** Where a question is asked, so that the answer can be found again from another page. */
export type Place = { path: string; name: string };

/** A question that is not sent yet. It stays when the person goes to another page. */
type Draft = { text: string; files?: ShifuFile[]; skill?: Skill };

function readDraft(key: string): Draft {
  return JSON.parse(sessionStorage.getItem(key) ?? '{"text":""}') as Draft;
}

const TRIES = 20;

export function Chat({
  place,
  draft,
  saved,
  tables,
  code,
  notebook,
  page,
  app,
  actions,
  appActions,
  suggestions = [],
  request,
  onRequestSent,
  placeholder,
  note,
  rules,
  onStarted,
  onlyHere,
  onUseCode,
}: {
  place: Place;
  /** Which draft belongs to this chat. */
  draft: string;
  saved?: SavedChat;
  tables: TableName[];
  /** Read when a question is sent, so Shifu gets the code as it is then. */
  code?: () => Code;
  notebook?: () => AskedNotebook;
  /** The address of the page beside the chat. The server reads what is on it. */
  page?: string;
  app?: () => AskedApp;
  actions?: NotebookActions;
  appActions?: AppActions;
  suggestions?: string[];
  /** A question that was asked with a button outside the chat. */
  request?: string;
  onRequestSent?: () => void;
  placeholder: string;
  note: ReactNode;
  rules: FileRules & { approves: boolean };
  /** A new chat was made. Its first answer is on its way. */
  onStarted: (id: number) => void;
  /** This is the page of Shifu. onStarted goes to the page of the new chat, so not when the person has left. */
  onlyHere?: boolean;
  onUseCode?: (language: Code["language"], code: string) => void;
}) {
  const [turns, setTurns] = useState<Turn[]>(saved?.questions ?? []);
  const [running, setRunning] = useState(saved?.running ?? undefined);
  const beside = useBeside();
  const draftKey = beside.draftKey(draft);
  const [before] = useState(() => readDraft(draftKey));
  const [text, setText] = useState(before.text);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const end = useRef<HTMLDivElement>(null);
  const attached = useFiles(rules, before.files);
  const chosen = useSkill(before.skill);
  const here = useRef(true);
  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);

  useEffect(() => {
    const { files } = attached;
    if (text || files.length || chosen.skill)
      sessionStorage.setItem(draftKey, JSON.stringify({ text, files, skill: chosen.skill }));
    else sessionStorage.removeItem(draftKey);
  }, [draftKey, text, attached.files, chosen.skill]);

  const latestActions = useRef(actions);
  latestActions.current = actions;

  const changeLast = (change: (turn: Turn) => Turn) => setTurns((all) => [...all.slice(0, -1), change(all.at(-1)!)]);

  /** Follows an answer to its end. Shifu goes on when the connection breaks, so this looks for it again. */
  async function watch(runId: string | null, chat: number, question: number) {
    for (let failed = 0; runId && here.current; ) {
      setRunning(runId);
      changeLast((turn) => ({ ...turn, status: "running" }));
      let isFirst = true;
      try {
        await follow<Event | { type: "end"; status: Status }>(`/shifu/runs/${runId}`, (events) => {
          if (!here.current) return;
          const news = events.filter((event) => event.type !== "end");
          const last = events.find((event) => event.type === "end");
          // It starts again from the beginning after a break.
          const from = isFirst ? [] : undefined;
          isFirst = false;
          failed = 0;
          changeLast((turn) => ({
            ...turn,
            events: add(from ?? turn.events, news),
            status: last?.status ?? "running",
          }));
          for (const event of news) if (event.type === "cell") latestActions.current?.suggest(event, question, true);
          if (last) runId = null;
        });
      } catch {
        // The next lines find out how it is.
      }
      if (!runId) break;
      failed++;
      await soon(Math.min(1000 * failed, 10_000));
      if (!here.current) return;
      try {
        const now = await api<SavedChat>(`/shifu/chats/${chat}`);
        runId = now.running;
        if (!runId) {
          setTurns(now.questions);
          suggestAgain(now.questions, true);
        }
      } catch (e) {
        if (failed < TRIES && !(e instanceof ApiError && e.status < 500)) continue;
        setError("The connection was lost. Shifu goes on with the answer. Open this page again to see it.");
        break;
      }
    }
    setRunning(undefined);
  }

  /** What the last answer proposed and nobody has decided about yet. */
  function suggestAgain(all: Turn[], live: boolean) {
    const last = all.at(-1);
    for (const event of last?.events ?? [])
      if (event.type === "cell") latestActions.current?.suggest(event, last!.id, live);
  }

  useEffect(() => {
    if (!saved) return;
    // An answer that was still being written when the chat was opened.
    if (saved.running) watch(saved.running, saved.id, saved.questions.at(-1)!.id);
    else suggestAgain(saved.questions, false);
  }, []);

  // A question of this chat that was asked in another browser tab, or just before the person left.
  useEffect(() => {
    if (!saved || running || busy || beside.waiting?.chat !== saved.id) return;
    const { question } = beside.waiting;
    if (question <= (turns.at(-1)?.id ?? 0)) return;
    api<SavedChat>(`/shifu/chats/${saved.id}`).then(
      (now) => {
        if (!here.current) return;
        setTurns(now.questions);
        if (now.running) watch(now.running, now.id, now.questions.at(-1)!.id);
        else suggestAgain(now.questions, false);
      },
      () => {},
    );
  }, [beside.waiting?.question]);

  // Seeing the answer takes the sign away from the button at the top.
  const { waiting, setWaiting } = beside;
  useEffect(() => {
    if (!saved || running || waiting?.chat !== saved.id || !turns.some((turn) => turn.id === waiting.question)) return;
    const seen = () => document.visibilityState === "visible" && setWaiting(undefined);
    seen();
    document.addEventListener("visibilitychange", seen);
    return () => document.removeEventListener("visibilitychange", seen);
  }, [running, waiting?.question, turns]);

  // Follow the answer, unless the person scrolled up to read.
  const nearEnd = useRef(true);
  useEffect(() => {
    const box = end.current?.closest(".shifu-panel") ?? document.documentElement;
    const target = box === document.documentElement ? window : box;
    const look = () => {
      nearEnd.current = box.scrollHeight - box.scrollTop - box.clientHeight < 160;
    };
    target.addEventListener("scroll", look);
    return () => target.removeEventListener("scroll", look);
  }, []);
  useEffect(() => {
    if (turns.length && nearEnd.current) end.current?.scrollIntoView({ block: "end" });
  }, [turns]);

  async function ask(question: string) {
    if (busy || running || attached.busy || !question.trim()) return;
    setBusy(true);
    setError("");
    const editor = code?.();
    const cells = notebook?.();
    try {
      const { chat_id, question_id, run_id, about } = await api<{
        chat_id: number;
        question_id: number;
        run_id: string;
        about: Asked | null;
      }>("/shifu/questions", "POST", {
        chat_id: saved?.id,
        question,
        tables,
        code: editor,
        notebook: cells,
        page,
        app: app?.(),
        files: attached.ids,
        skill: chosen.skill?.id,
      });
      // The person can have left in the meantime.
      sessionStorage.removeItem(draftKey);
      const path = onlyHere ? `/shifu/${chat_id}` : place.path;
      beside.setWaiting({ question: question_id, chat: chat_id, path, place: place.name, ready: false });
      if (!saved && (here.current || !onlyHere)) onStarted(chat_id);
      if (!here.current) return;
      setText("");
      chosen.clear();
      attached.clear();
      if (!saved) return;
      nearEnd.current = true;
      const sent = { code: about, skill: chosen.skill?.name ?? null, files: attached.files };
      setTurns((all) => [...all, { id: question_id, question, status: "running", events: [], ...sent }]);
      watch(run_id, chat_id, question_id);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!request || busy || running) return;
    onRequestSent?.();
    ask(request);
  }, [request, busy, running]);

  function send(event: FormEvent) {
    event.preventDefault();
    ask(text);
  }

  return (
    <div className="chat">
      {turns.map((turn) => (
        <TurnView
          key={turn.id}
          turn={turn}
          isLast={turn === turns.at(-1)}
          approves={rules.approves}
          actions={actions}
          appActions={appActions}
          onUseCode={onUseCode}
        />
      ))}
      <form className="ask" onSubmit={send}>
        <ErrorText>{error}</ErrorText>
        {!running && suggestions.length > 0 && (
          <div className="buttons">
            {suggestions.map((suggestion) => (
              <button key={suggestion} type="button" disabled={busy} onClick={() => ask(suggestion)}>
                {suggestion}
              </button>
            ))}
          </div>
        )}
        {attached.waiting}
        {chosen.chosen}
        <div
          className="card ask-box"
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => {
            e.preventDefault();
            attached.add(e.dataTransfer.files);
          }}
        >
          <div className="extras">
            {attached.button}
            <button type="button" className="icon" title="Use a skill (/)" aria-label="Use a skill" onClick={chosen.choose}>
              <BookOpen size={18} />
            </button>
          </div>
          <textarea
            aria-label="Your question"
            autoFocus
            rows={Math.min(8, Math.max(2, text.split("\n").length))}
            maxLength={10_000}
            placeholder={turns.length ? "Ask something else" : placeholder}
            value={text}
            onChange={(e) => {
              if (e.target.value === "/" && !text) return chosen.choose();
              setText(e.target.value);
            }}
            onPaste={(e) => {
              if (!e.clipboardData.files.length) return;
              e.preventDefault();
              attached.add(e.clipboardData.files);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) send(e);
            }}
          />
          {running ? (
            <button
              type="button"
              className="primary"
              onClick={() => api(`/shifu/runs/${running}/stop`, "POST").catch(() => {})}
            >
              <Square size={16} fill="currentColor" /> Stop
            </button>
          ) : (
            <button className="primary" disabled={busy || attached.busy || !text.trim()} aria-label="Send" title="Send (Enter)">
              <SendHorizontal size={18} />
            </button>
          )}
        </div>
        <small className="muted">{note}</small>
      </form>
      <div ref={end} />
    </div>
  );
}

function TurnView({
  turn,
  isLast,
  approves,
  actions,
  appActions,
  onUseCode,
}: {
  turn: Turn;
  isLast: boolean;
  approves: boolean;
  actions?: NotebookActions;
  appActions?: AppActions;
  onUseCode?: (language: Code["language"], code: string) => void;
}) {
  const results = new Map(turn.events.filter((event) => event.type === "result").map((result) => [result.id, result]));
  const last = turn.events.at(-1);
  const worked = turn.events.findLast((event) => event.type === "sql" && results.get(event.id)?.status === "done") as
    | Extract<Event, { type: "sql" }>
    | undefined;
  const working =
    turn.status === "running" &&
    (last?.type === "sql" ? "Running the query…" : last?.type === "text" ? "Writing…" : "Thinking…");
  return (
    <>
      <div className="question">
        {turn.question}
        <FileList files={turn.files} />
        {turn.skill && <small className="muted">With the skill {turn.skill}</small>}
        {turn.code && "cells" in turn.code && (
          <small className="muted">
            With the notebook{turn.code.selected && `, cell ${turn.code.selected} selected`}
          </small>
        )}
        {turn.code && "page" in turn.code && <small className="muted">On {turn.code.page}</small>}
        {turn.code && "source" in turn.code && turn.code.source.trim() && (
          <details>
            <summary>
              <ChevronRight size={14} /> With {{ sql: "SQL", python: "Python", rust: "Rust" }[turn.code.language]} from the editor
            </summary>
            <pre>{turn.code.source}</pre>
            {turn.code.error && <pre className="error">{turn.code.error}</pre>}
          </details>
        )}
      </div>
      <div className="answer" aria-live="polite" aria-busy={turn.status === "running"}>
        {turn.events.map((event, i) => {
          switch (event.type) {
            case "text":
              return (
                <AnswerText
                  key={i}
                  text={event.text}
                  writing={turn.status === "running" && event === last}
                  onUseCode={onUseCode}
                />
              );
            case "error":
              return <ErrorText key={i}>{event.text}</ErrorText>;
            case "looked":
              return (
                <p key={i} className="muted looked">
                  <Table2 size={14} /> Looked at the columns of {event.tables.join(", ")}
                </p>
              );
            case "skill":
              return (
                <p key={i} className="muted looked">
                  <BookOpen size={14} /> Used the skill {event.name}
                </p>
              );
            case "change":
              return <TableChangeCard key={i} proposal={event} question={turn.id} ready={turn.status !== "running"} />;
            case "app":
              return (
                <AppCard
                  key={i}
                  proposal={event}
                  actions={appActions}
                  isLast={isLast}
                  ready={turn.status !== "running"}
                />
              );
            case "memory":
              return <MemoryCard key={i} proposal={event} question={turn.id} ready={turn.status !== "running"} />;
            case "presentation":
              return (
                <PresentationCard key={i} proposal={event} question={turn.id} ready={turn.status !== "running"} />
              );
            case "sql":
              return <Query key={i} title={event.title} sql={event.sql} chart={event.chart} result={results.get(event.id)} />;
            case "cell":
              return <ProposedCell key={i} proposal={event} actions={actions} />;
          }
        })}
        {working && (
          <p className="muted" role="status">
            {working}
          </p>
        )}
        {turn.status === "stopped" && <p className="muted">Stopped</p>}
        {turn.status === "failed" && !turn.events.some((event) => event.type === "error") && (
          <ErrorText>This answer was cut off. Ask again.</ErrorText>
        )}
        {turn.status === "done" && (
          <RateAnswer
            question={turn.id}
            text={turn.question}
            sql={worked?.sql}
            saved={turn.rating}
            approves={approves}
          />
        )}
      </div>
    </>
  );
}

/** A cell that Shifu proposed. Beside the notebook, its code is shown in the notebook itself. */
function ProposedCell({ proposal, actions }: { proposal: Proposal; actions?: NotebookActions }) {
  const { cell, after, language, was, number, source, chart } = proposal;
  const isNew = after !== null;
  const now = actions?.numberOf(cell);
  const accepted = actions?.accepted(proposal);
  const open = actions?.isOpen(proposal);
  const undo = accepted ? actions?.undo(proposal) : undefined;
  const types = { sql: "SQL", python: "Python", rust: "Rust", text: "text" };
  const type = types[language];
  const title = isNew
    ? `New ${type} cell${now ? ` ${now}` : number ? ` after cell ${number}` : " at the top"}`
    : `Change to cell ${now ?? number}`;
  return (
    <section className="card query" aria-label={title}>
      <h3>{title}</h3>
      {(was || chart) && (
        <p className="muted note">
          {[was && `From ${types[was]} to ${type}`, chart && `Shown as: ${CHARTS[chart.type].name}`]
            .filter(Boolean)
            .join(" · ")}
        </p>
      )}
      {!actions && <CodeBlock code={source} />}
      {actions && (
        <div className="buttons">
          {accepted ? (
            <>
              <span className="muted done" role="status">
                <Check size={16} /> Accepted
              </span>
              <button onClick={() => actions.show(cell)}>Show</button>
              {undo && <button onClick={undo}>Undo</button>}
            </>
          ) : open ? (
            <>
              <button className="primary" onClick={() => actions.accept(proposal)}>
                Accept
              </button>
              <button onClick={() => actions.reject(proposal)}>Reject</button>
              <button onClick={() => actions.show(cell)}>Show</button>
            </>
          ) : isNew || now ? (
            <>
              <span className="muted">
                {
                  {
                    accepted: "Accepted, and changed after that",
                    undone: "Undone",
                    rejected: "Not used",
                    unknown: "Not in the notebook now",
                  }[actions.decision(proposal) ?? "unknown"]
                }
              </span>
              <button onClick={() => actions.reopen(proposal)}>Look at it again</button>
            </>
          ) : (
            <p className="muted">This cell is no longer in the notebook.</p>
          )}
        </div>
      )}
    </section>
  );
}

/** A query that Shifu ran. The SQL is always shown, so the answer can be checked. */
const Query = memo(function Query({
  title,
  sql,
  chart,
  result,
}: {
  title: string;
  sql: string;
  chart?: ChartSettings;
  result?: Result;
}) {
  return (
    <section className="card query" aria-label={title}>
      <h3>{title}</h3>
      <CodeBlock code={sql} language="sql" />
      {result?.status === "failed" && <p className="muted note">This query failed: {result.error}</p>}
      {result?.status === "done" && (
        <ResultRows
          result={result}
          name={title}
          count={result.more ? `First ${formatRows(result.rows.length)}` : formatRows(result.rows.length)}
          chart={chart}
        />
      )}
    </section>
  );
});

const AnswerText = memo(function AnswerText({
  text,
  writing,
  onUseCode,
}: {
  text: string;
  /** More is coming, so the code in it can be incomplete. */
  writing: boolean;
  onUseCode?: (language: Code["language"], code: string) => void;
}) {
  return (
    <SafeMarkdown
      components={{
        // Text from a table can end up in an answer, so a link shows where it goes and can't be clicked.
        a: ({ href, children }) => (
          <span>
            {children} ({href})
          </span>
        ),
        pre: ({ children }) => {
          const block = isValidElement<{ className?: string; children?: ReactNode }>(children) ? children.props : {};
          const language = /language-(\w+)/.exec(block.className ?? "")?.[1];
          return (
            <CodeBlock
              code={String(block.children ?? "").trimEnd()}
              language={language}
              writing={writing}
              onUse={onUseCode}
            />
          );
        },
      }}
    >
      {text}
    </SafeMarkdown>
  );
});

function CodeBlock({
  code,
  language,
  writing,
  onUse,
}: {
  code: string;
  language?: string;
  writing?: boolean;
  onUse?: (language: Code["language"], code: string) => void;
}) {
  const [copied, setCopied] = useState(false);
  const navigate = useNavigate();
  const known = language === "sql" || language === "python" || language === "rust" ? language : undefined;
  return (
    <div className="code-block">
      <pre>{code}</pre>
      <div className="buttons" hidden={writing}>
        {onUse && known ? (
          <button type="button" onClick={() => onUse(known, code)}>
            <Check size={16} /> Use this code
          </button>
        ) : (
          known === "sql" && (
            <button
              type="button"
              className="icon"
              title="Open in the SQL editor"
              aria-label="Open in the SQL editor"
              onClick={() => navigate("/sql", { state: { text: code } })}
            >
              <SquareTerminal size={16} />
            </button>
          )
        )}
        {/* The browser only allows copying over https and on this computer. */}
        {navigator.clipboard && (
          <button
            type="button"
            className="icon"
            title={copied ? "Copied" : "Copy"}
            aria-label={copied ? "Copied" : "Copy"}
            onClick={() =>
              navigator.clipboard.writeText(code).then(() => {
                setCopied(true);
                setTimeout(() => setCopied(false), 1500);
              })
            }
          >
            {copied ? <Check size={16} /> : <Copy size={16} />}
          </button>
        )}
      </div>
    </div>
  );
}
