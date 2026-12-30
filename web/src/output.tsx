import { Send } from "lucide-react";
import { lazy, Suspense } from "react";
import type { Figure } from "plotly.js-strict-dist-min";
import { AllowSites } from "./allow-sites";
import type { ChartSettings } from "./chart-data";
import { ResultRows } from "./chart-view";
import type { Column } from "./data";
import { SafeMarkdown } from "./markdown";
import { formatRows, type Result, summary } from "./results";

const PlotlyFigure = lazy(() => import("./plotly"));

/** Something that a cell or a query shows. */
export type Output =
  | { type: "text" | "error" | "note" | "markdown"; text: string }
  /** A PNG in base64, or an SVG. */
  | { type: "image"; data?: string; svg?: string }
  /** Web addresses that the cell asked for and an admin has not allowed. */
  | { type: "blocked"; sites: string[] }
  /** Nothing was sent to an AI model yet, because the person has to agree to so many questions. */
  | { type: "agree"; text: string; questions: number }
  | { type: "plotly"; figure: Figure }
  | { type: "table"; columns: Column[]; rows: (string | null)[][]; row_count: number; column_count: number }
  | ({ type: "sql" } & Pick<Result, "kind" | "columns" | "rows" | "row_count" | "more" | "nothing">);

export function OutputView({
  output,
  name,
  folded = false,
  chart,
  onChart,
  onAgree,
}: {
  output: Output;
  name: string;
  /** Something next to it says already what is wrong, so the error itself can wait. */
  folded?: boolean;
  /** How a table is shown. */
  chart?: ChartSettings;
  onChart?: (chart?: ChartSettings) => void;
  /** Runs it again, with a yes to this many questions. */
  onAgree?: (questions: number) => void;
}) {
  switch (output.type) {
    case "text":
      return <pre className="output">{output.text}</pre>;
    case "error":
      return folded ? (
        <details>
          <summary className="muted">The whole error</summary>
          <pre className="output error">{output.text}</pre>
        </details>
      ) : (
        <pre className="output error" role="alert">
          {output.text}
        </pre>
      );
    case "note":
      return <p className="muted">{output.text}</p>;
    case "blocked":
      return <AllowSites sites={output.sites} />;
    case "agree":
      return <Agree {...output} onAgree={onAgree} />;
    case "markdown":
      return <SafeMarkdown>{output.text}</SafeMarkdown>;
    case "image":
      return (
        <img
          className="output-image"
          src={
            output.svg
              ? `data:image/svg+xml,${encodeURIComponent(output.svg)}`
              : `data:image/png;base64,${output.data}`
          }
          alt="Chart made by this cell"
        />
      );
    case "plotly":
      return (
        <Suspense fallback={<p className="muted">Loading the chart…</p>}>
          <PlotlyFigure figure={output.figure} />
        </Suspense>
      );
    case "sql":
    case "table": {
      const { columns, rows } = output;
      const count =
        output.type === "sql"
          ? summary(output)
          : output.row_count > rows.length
            ? `First ${formatRows(rows.length)} of ${output.row_count.toLocaleString()}`
            : formatRows(rows.length);
      return (
        <ResultRows
          result={{ columns, rows, more: output.type === "sql" ? output.more : output.row_count > rows.length }}
          name={name}
          count={count}
          chart={chart}
          onChart={onChart}
        />
      );
    }
  }
}

/** Asks before many questions go to an AI model, because each one costs money. */
export function Agree({
  text,
  questions,
  onAgree,
}: {
  text: string;
  questions: number;
  onAgree?: (questions: number) => void;
}) {
  return (
    <div className="blocked-sites" role="status">
      <p>
        <b>Nothing was sent yet.</b> {text}
      </p>
      {onAgree && (
        <div className="buttons">
          <button onClick={() => onAgree(questions)}>
            <Send size={16} /> Send {questions.toLocaleString()} questions
          </button>
        </div>
      )}
    </div>
  );
}
