import type { Column } from "./data";

type Kind =
  | "select" | "explain" | "history" | "describe" | "use"
  | "create" | "make" | "replace" | "insert" | "update" | "delete" | "merge" | "copy"
  | "alter" | "rename" | "restore" | "drop" | "undrop"
  | "create_view" | "replace_view" | "drop_view" | "create_schema" | "drop_schema";
type Step = { kind: Kind; row_count: number | null };

export type Result = {
  id: string;
  kind: Kind | null;
  status: "done" | "failed" | "stopped";
  error: string | null;
  /** What it asked AI models. */
  note?: string | null;
  /** So many questions to AI models would go out, if the person says yes. */
  needs_yes?: number | null;
  /** The error can hold a value from a table. */
  error_quotes_data: boolean;
  seconds: number;
  columns: Column[];
  rows: (string | null)[][];
  row_count: number | null;
  more: boolean;
  /** Why nothing had to happen, such as for IF NOT EXISTS. */
  nothing?: string;
  /** What Databricks knows and LakeDojo's tables don't have. */
  left_out?: string[];
  /** The SQL in the engine's own words, when it was written in Databricks' words. */
  ran_as?: string;
  /** For several statements: what each of them did. The rest is about the last one. */
  steps?: Step[];
};

/** The kinds that change no table. */
export const READS = new Set<Kind>(["select", "explain", "history", "describe", "use"]);

export const formatRows = (count: number) => `${count.toLocaleString()} ${count === 1 ? "row" : "rows"}`;
export function formatSeconds(seconds: number): string {
  if (seconds < 0.1) return "under 0.1 s";
  return seconds < 10 ? `${seconds.toFixed(1)} s` : `${Math.round(seconds)} s`;
}

const DONE: Partial<Record<Kind, string>> = {
  insert: "added",
  update: "changed",
  delete: "deleted",
  copy: "new or changed",
  merge: "added, changed or deleted",
};
const SAID: Partial<Record<Kind, string>> = {
  drop: "Table moved to the trash",
  undrop: "Table restored from the trash",
  make: "Table created",
  alter: "Table changed",
  rename: "Table renamed",
  restore: "Table restored",
  create_view: "View created",
  replace_view: "View saved",
  drop_view: "View moved to the trash",
  create_schema: "Schema created",
  drop_schema: "Schema deleted",
  use: "Schema chosen",
  explain: "The plan of the engine",
};

/** What a statement did, such as "3 rows added". */
export function summary({
  kind,
  row_count,
  rows,
  more,
  nothing,
}: Pick<Result, "kind" | "row_count" | "rows" | "more" | "nothing">): string {
  if (nothing) return nothing.replace(/\.$/, "");
  if (kind && SAID[kind]) return SAID[kind];
  if (kind === "replace") return `Table replaced with ${formatRows(row_count ?? 0)}`;
  if (kind === "create") return `Table created with ${formatRows(row_count ?? 0)}`;
  if (kind && READS.has(kind)) return more ? `First ${formatRows(rows.length)}` : formatRows(rows.length);
  return `${formatRows(row_count ?? 0)} ${(kind && DONE[kind]) ?? ""}`;
}

/** What the statements before the last one did, such as "5 statements. Before the last: 3 rows added; ". */
export function stepsText(steps: Step[]): string {
  const before = steps
    .slice(0, -1)
    .filter(({ kind }) => !READS.has(kind))
    .map(({ kind, row_count }) => summary({ kind, row_count, rows: [], more: false }));
  return `${steps.length} statements${before.length ? `: ${before.join("; ")}. Last one` : ""}: `;
}

export function download({ columns, rows }: Pick<Result, "columns" | "rows">, name: string) {
  const cell = (value: string | null) =>
    value === null ? "" : value === "" || /[",\r\n]/.test(value) ? `"${value.replaceAll('"', '""')}"` : value;
  const lines = [columns.map((column) => column.name), ...rows].map((row) => row.map(cell).join(","));
  // The mark at the start tells Excel that this is UTF-8.
  saveFile(new Blob([`\ufeff${lines.join("\r\n")}\r\n`], { type: "text/csv" }), `${name}.csv`);
}

export function saveFile(content: Blob, name: string) {
  const url = URL.createObjectURL(content);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
