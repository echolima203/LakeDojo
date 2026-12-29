import { type CSSProperties, useRef, useState } from "react";
import { useData } from "./data";
import { ErrorText } from "./ui";

type Sum = { questions: number; cost: number };

type Costs = Sum & {
  since: string | null;
  steps: (Sum & { start: string })[];
  people: (Sum & { id: number | null; name: string | null })[];
  models: {
    model: string;
    questions: number;
    /** Null for another service, because LakeDojo doesn't know its prices. */
    cost: number | null;
    read: number;
    read_from_cache: number;
    written: number;
  }[];
};

const SOURCES = { shifu: "Shifu", ai_query: "AI models in SQL and Python" };
type Source = keyof typeof SOURCES;

const PERIODS = { month: "This month", "last-month": "Last month", year: "Last 12 months" };
type Period = keyof typeof PERIODS;

const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;

const dollars = (amount: number, digits = 2) =>
  amount.toLocaleString(undefined, {
    style: "currency",
    currency: "USD",
    currencyDisplay: "narrowSymbol",
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
const money = (amount: number) => (amount > 0 && amount < 0.005 ? `under ${dollars(0.01)}` : dollars(amount));
const questions = (count: number) => `${count.toLocaleString()} ${count === 1 ? "question" : "questions"}`;

/** "claude-opus-5-6" becomes "Claude Opus 5.6". */
const modelName = (id: string) =>
  id
    .replace(/-(\d+)-(\d{1,2})(?!\d)/, " $1.$2")
    .replaceAll("-", " ")
    .replace(/\b[a-z]/g, (letter) => letter.toUpperCase());

/** For admins: what the use of the Claude API costs. Never what people asked. */
export function CostsPage() {
  const [period, setPeriod] = useState<Period>("month");
  const [of, setOf] = useState<Source>("shifu");
  const shifu = of === "shifu";
  const { data, error } = useData<Costs>(`/costs?of=${of}&period=${period}&zone=${encodeURIComponent(zone)}`);
  // The last numbers stay while the next ones load, so that the page doesn't jump.
  const last = useRef<{ costs: Costs; period: Period }>(undefined);
  if (data) last.current = { costs: data, period };
  const shown = last.current;

  return (
    <>
      <h1>Costs</h1>
      <p className="muted about">
        What the use of the Claude API costs. This is an estimate, from the tokens in each answer and Anthropic's
        list prices, without tax. The real bill is in the{" "}
        <a href="https://platform.claude.com/usage" target="_blank" rel="noreferrer">
          Claude Console
        </a>
        .
      </p>
      <div className="switch" role="group" aria-label="What for">
        {Object.entries(SOURCES).map(([value, label]) => (
          <button key={value} aria-pressed={of === value} onClick={() => setOf(value as Source)}>
            {label}
          </button>
        ))}
      </div>
      <div className="switch" role="group" aria-label="Period">
        {Object.entries(PERIODS).map(([value, label]) => (
          <button key={value} aria-pressed={period === value} onClick={() => setPeriod(value as Period)}>
            {label}
          </button>
        ))}
      </div>
      <ErrorText>{error}</ErrorText>
      {shown && !error && (
        <div className={data ? "costs" : "costs loading"}>
          <section className="card spent" aria-label="Estimated costs">
            <p className="total">{money(shown.costs.cost)}</p>
            <p className="muted">
              {questions(shown.costs.questions)}
              {shown.costs.since && `, counted since ${new Date(shown.costs.since).toLocaleDateString()}`}
            </p>
            {shown.costs.cost > 0 ? (
              <Chart steps={shown.costs.steps} monthly={shown.period === "year"} />
            ) : (
              <p className="muted nothing">
                {shown.costs.questions > 0
                  ? "Claude was not used in this period. LakeDojo doesn't know what another service costs."
                  : shifu
                    ? "Nobody asked Shifu anything in this period."
                    : "Nobody used ai_query in this period."}
              </p>
            )}
          </section>
          {shown.costs.people.length > 0 && (
            <>
              <h2 className="section">By person</h2>
              <div className="card table numbers">
                <table>
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Questions</th>
                      <th>Estimated cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shown.costs.people.map((person) => (
                      <tr key={person.id}>
                        <td>{person.name ?? "Someone who was removed"}</td>
                        <td>{person.questions.toLocaleString()}</td>
                        <td>{money(person.cost)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <h2 className="section">By model</h2>
              <div className="card table numbers">
                <table>
                  <thead>
                    <tr>
                      <th>Model</th>
                      <th>Tokens read</th>
                      <th>Read from cache</th>
                      <th>Tokens written</th>
                      <th>Estimated cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shown.costs.models.map((model) => (
                      <tr key={`${model.model} ${model.cost === null}`}>
                        <td>{model.cost === null ? model.model : modelName(model.model)}</td>
                        <td>{model.read.toLocaleString()}</td>
                        <td>{model.read_from_cache.toLocaleString()}</td>
                        <td>{model.written.toLocaleString()}</td>
                        <td>{model.cost === null ? "Not known" : money(model.cost)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="muted note">
                Tokens are pieces of words.{" "}
                {shifu
                  ? "Claude reads the chat so far again with each question, and most of that comes from its cache at a much lower price."
                  : "Here, each different text that a query or cell sends counts as one question."}
                {shown.costs.models.some((model) => model.cost === null) &&
                  " LakeDojo doesn't know the prices of other services, so they are not in the amounts on this page."}
              </p>
            </>
          )}
        </div>
      )}
    </>
  );
}

function Chart({ steps, monthly }: { steps: Costs["steps"]; monthly: boolean }) {
  const highest = Math.max(...steps.map((step) => step.cost));
  const size = 10 ** Math.floor(Math.log10(highest));
  const top = [1, 2, 5, 10].map((n) => n * size).find((n) => n >= highest) ?? highest;
  const digits = Math.max(2, 1 - Math.floor(Math.log10(top)));
  const date = (start: string, options: Intl.DateTimeFormatOptions) =>
    new Date(`${start}T00:00`).toLocaleDateString(undefined, options);
  const full = (start: string) =>
    date(start, monthly ? { month: "long", year: "numeric" } : { weekday: "short", day: "numeric", month: "long" });
  return (
    <>
      <div className="chart" role="group" aria-label={`Estimated cost per ${monthly ? "month" : "day"}`}>
        {[top, top / 2, 0].map((value) => (
          <div key={value} className="grid-line" style={{ bottom: `${(value / top) * 100}%` }} aria-hidden>
            <span>{dollars(value, value ? digits : 0)}</span>
          </div>
        ))}
        <div className="bars">
          {steps.map((step, i) => {
            const label = `${full(step.start)}: ${money(step.cost)}, ${questions(step.questions)}`;
            return (
              <div
                key={step.start}
                className={i < steps.length / 2 ? "bar" : "bar later"}
                {...(step.cost > 0 ? { role: "img", "aria-label": label, tabIndex: 0 } : { "aria-hidden": true })}
                style={{ "--height": `${(step.cost / top) * 100}%` } as CSSProperties}
              >
                <span className="tip" aria-hidden>
                  <b>{money(step.cost)}</b>
                  <span>{questions(step.questions)}</span>
                  <span className="muted">{full(step.start)}</span>
                </span>
                {(monthly || i % 7 === 0) && (
                  <span className="when" aria-hidden>
                    {date(step.start, monthly ? { month: "short" } : { day: "numeric", month: "short" })}
                  </span>
                )}
              </div>
            );
          })}
        </div>
      </div>
      <details className="numbers">
        <summary>Show as a table</summary>
        <table>
          <thead>
            <tr>
              <th>{monthly ? "Month" : "Day"}</th>
              <th>Questions</th>
              <th>Estimated cost</th>
            </tr>
          </thead>
          <tbody>
            {steps
              .filter((step) => step.cost > 0)
              .map((step) => (
                <tr key={step.start}>
                  <td>{full(step.start)}</td>
                  <td>{step.questions.toLocaleString()}</td>
                  <td>{money(step.cost)}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </details>
    </>
  );
}
