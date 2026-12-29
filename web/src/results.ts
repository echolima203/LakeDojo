import type { Column } from "./data";

export type Result = {
  id: string;
  kind: "select" | "create" | "replace" | "insert" | "update" | "delete" | "drop" | "copy" | "create_view" | "replace_view" | "drop_view" | null;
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
};

export const formatRows = (count: number) => `${count.toLocaleString()} ${count === 1 ? "row" : "rows"}`;
export function formatSeconds(seconds: number): string {
  if (seconds < 0.1) return "under 0.1 s";
  return seconds < 10 ? `${seconds.toFixed(1)} s` : `${Math.round(seconds)} s`;
}

const DONE = { insert: "added", update: "changed", delete: "deleted", copy: "new or changed" };

/** What a statement did, such as "3 rows added". */
export function summary({ kind, row_count, rows, more }: Pick<Result, "kind" | "row_count" | "rows" | "more">): string {
  if (kind === "drop") return "Table deleted";
  if (kind === "create_view") return "View created";
  if (kind === "replace_view") return "View saved";
  if (kind === "drop_view") return "View deleted";
  if (kind === "replace") return `Table replaced with ${formatRows(row_count ?? 0)}`;
  if (kind === "create") return `Table created with ${formatRows(row_count ?? 0)}`;
  if (kind === "select") return more ? `First ${formatRows(rows.length)}` : formatRows(rows.length);
  return `${formatRows(row_count ?? 0)} ${kind ? DONE[kind] : ""}`;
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
