import { Plus, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { api } from "./api";
import { type ConnectedTree, MOST_TABLES, type RemoteTable, TableIcon } from "./connected";
import { ColumnPicker } from "./chart-view";
import type { useTables } from "./tables";
import {
  canSplit,
  type Choice,
  type Field,
  type FilterType,
  HOW,
  type How,
  mostValues,
  newChoice,
  takesRows,
  type Value,
  type WidgetType,
} from "./widget-sql";

const SHOWN = 50;
type Found = { path: string[]; view?: boolean };
type Tables = ReturnType<typeof useTables>;

/** The tables and views that have all of the words in their name. */
function useNames({ tree, connected }: Tables, text: string) {
  const [more, setMore] = useState<Found[]>([]);
  const words = text.trim().toLowerCase();
  // The server has more of a very long list than the page.
  const cut = connected.some((one) => (one.tables?.length ?? 0) >= MOST_TABLES);
  useEffect(() => {
    setMore([]);
    if (!cut || !words) return;
    let current = true;
    const timer = setTimeout(() => {
      api<{ of: string; schema: string; name: string }[]>(`/names/connected?${new URLSearchParams({ words })}`).then(
        (found) => current && setMore(found.map((t) => ({ path: [t.of, t.schema, t.name] }))),
        () => undefined,
      );
    }, 250);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [cut, words]);
  return useMemo(() => {
    const all: Found[] = [
      ...(tree ?? []).flatMap((s) => s.tables.map((t) => ({ path: [s.schema, t.name], view: t.view }))),
      ...connected.flatMap((one) =>
        (one.tables ?? []).map((t) => ({ path: [one.connection, t.schema, t.name], view: t.view })),
      ),
    ];
    const known = new Set(all.map((one) => one.path.join("\n")));
    all.push(...more.filter((one) => !known.has(one.path.join("\n"))));
    return all.filter(({ path }) => {
      const name = path.join(".").toLowerCase();
      return words.split(/\s+/).every((word) => name.includes(word));
    });
  }, [tree, connected, more, words]);
}

function TablePicker({ tables, onChoose }: { tables: Tables; onChoose: (path: string[]) => void }) {
  const [text, setText] = useState("");
  const found = useNames(tables, text);
  const waiting = !tables.tree || tables.connected.some((one) => !one.tables && !one.error);
  return (
    <div className="table-picker">
      <input
        type="search"
        className="filter"
        aria-label="Find a table or view"
        placeholder="Find a table or view"
        value={text}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key !== "Enter") return;
          event.preventDefault(); // It would save the widget.
          if (found.length === 1) onChoose(found[0].path);
        }}
      />
      <ul>
        {found.slice(0, SHOWN).map(({ path, view }) => (
          <li key={path.join("\n")}>
            <button type="button" onClick={() => onChoose(path)}>
              <TableIcon view={view} />
              <span>
                <span className="muted">{path.slice(0, -1).join(".")}.</span>
                {path[path.length - 1]}
              </span>
            </button>
          </li>
        ))}
      </ul>
      {found.length > SHOWN && <p className="muted">And {(found.length - SHOWN).toLocaleString()} more. Type a part of the name.</p>}
      {found.length === 0 && <p className="muted">{waiting ? "Looking…" : "No table or view has this in its name."}</p>}
    </div>
  );
}

const kindOf = (type: string): Field["kind"] =>
  type.endsWith("number") ? "number" : type.startsWith("date") ? "time" : "other";

/** The columns of a table, once they are there. */
function useFields({ tree, connected, loadColumns, loadConnectedColumns }: Tables, table?: string[]): Field[] | undefined {
  const [asked, setAsked] = useState("");
  const [connection, schema, name] = table?.length === 3 ? table : ["", ...(table ?? [])];
  const own = tree?.find((s) => s.schema === schema)?.tables.find((t) => t.name === name);
  const there = findConnected(connected, connection, schema, name);
  const columns = connection ? there?.columns : own?.columns;
  const key = table?.join("\n") ?? "";
  // Loading fills the lists, so it has to wait until they are there themselves.
  const ready = connection ? !!connected.find((one) => one.connection === connection)?.tables : !!own;
  useEffect(() => {
    if (!key || columns || !ready || asked === key) return;
    setAsked(key);
    if (connection) loadConnectedColumns(connection, there ?? ({ schema, name, sql: "" } satisfies RemoteTable));
    else loadColumns(schema, name);
  }, [key, columns, ready, asked]);
  return useMemo(
    () =>
      columns?.map((column) => {
        const kind = (column as Partial<Field>).kind;
        return { name: column.name, kind: kind ?? kindOf(column.type) };
      }),
    [columns],
  );
}
const findConnected = (connected: ConnectedTree, connection: string, schema: string, name: string) =>
  connected.find((one) => one.connection === connection)?.tables?.find((t) => t.schema === schema && t.name === name);

const GROUPS: Partial<Record<WidgetType, string>> = {
  line: "Along the bottom",
  area: "Along the bottom",
  combo: "Along the bottom",
  pie: "Slices for each",
  donut: "Slices for each",
  heatmap: "Columns",
  pivot: "Rows",
  table: "Rows for each",
  map: "Country",
};
const SPLITS: Partial<Record<WidgetType, string>> = { heatmap: "Rows", pivot: "Columns" };
const STEPS: Record<Choice["step"], string> = {
  "": "Each time as it is",
  day: "Day",
  week: "Week",
  month: "Month",
  quarter: "Quarter",
  year: "Year",
};
const MOST = [5, 10, 20, 50];

/** Makes a widget from a table and its columns. LakeDojo writes the SQL. */
export function FieldChooser({
  type,
  choice,
  filters,
  tables,
  onChange,
}: {
  type: WidgetType;
  choice?: Choice;
  filters: { name: string; label: string; type: FilterType }[];
  tables: Tables;
  onChange: (choice: Choice) => void;
}) {
  const [picking, setPicking] = useState(!choice);
  const fields = useFields(tables, choice?.table);

  if (!choice || picking)
    return (
      <>
        <b>Table or view</b>
        <TablePicker
          tables={tables}
          onChoose={(table) => {
            setPicking(false);
            if (table.join("\n") !== choice?.table.join("\n")) onChange(newChoice(table));
          }}
        />
      </>
    );

  const change = (part: Partial<Choice>) => onChange({ ...choice, ...part });
  const names = (kind?: Field["kind"]) => (fields ?? []).filter((f) => !kind || f.kind === kind).map((f) => f.name);
  const isTime = (name: string) => fields?.find((field) => field.name === name)?.kind === "time";
  const numbers = names("number");
  const rows = takesRows(type, choice);
  const points = type === "map" && !!choice.lat;
  const values = choice.values.slice(0, Math.max(1, mostValues(type, choice)));
  const change1 = (at: number, value: Value) => change({ values: choice.values.map((v, i) => (i === at ? value : v)) });
  const group = (group: string) => change({ group, step: isTime(group) ? "month" : "" });

  return (
    <>
      <div className="title-row">
        <span className="chosen-table">
          <b>Table or view</b> {choice.table.join(".")}
        </span>
        <button type="button" onClick={() => setPicking(true)}>
          Change
        </button>
      </div>
      {!fields ? (
        <p className="muted">Loading the columns…</p>
      ) : (
        <>
          {(type === "scatter" || type === "histogram" || points) && (
            <div className="pickers">
              <ColumnPicker
                label={points ? "Latitude" : type === "scatter" ? "Along the bottom" : "Number"}
                value={choice.lat}
                names={numbers}
                onChange={(lat) => change({ lat })}
              />
              {type !== "histogram" && (
                <ColumnPicker
                  label={points ? "Longitude" : "Upwards"}
                  value={choice.lon}
                  names={numbers}
                  onChange={(lon) => change({ lon })}
                />
              )}
            </div>
          )}
          {type === "map" && numbers.length > 1 && (
            <button
              type="button"
              className="link"
              onClick={() =>
                change(
                  points
                    ? { lat: "", lon: "", group: "" }
                    : {
                        lat: numbers.find((n) => /^lat/i.test(n)) ?? numbers[0],
                        lon: numbers.find((n) => /^(lon|lng)/i.test(n)) ?? numbers[1],
                        group: "",
                      },
                )
              }
            >
              {points ? "Show countries instead" : "Show points with a latitude and longitude instead"}
            </button>
          )}
          {type !== "scatter" && type !== "histogram" && type !== "counter" && (
            <div className="pickers">
              <ColumnPicker
                label={points ? "Name" : (GROUPS[type] ?? "Bars for each")}
                value={choice.group}
                names={names()}
                empty={type === "table" ? "All rows" : points ? "No name" : undefined}
                onChange={group}
              />
              {!rows && isTime(choice.group) && type !== "map" && (
                <label className="field">
                  <b>Per</b>
                  <select value={choice.step} onChange={(e) => change({ step: e.target.value as Choice["step"] })}>
                    {Object.entries(STEPS).map(([step, name]) => (
                      <option key={step} value={step}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
          )}
          {!rows && (
            <fieldset className="values">
              <legend>{type === "combo" ? "Values (the last one is the line)" : values.length > 1 ? "Values" : "Value"}</legend>
              {values.map((value, at) => (
                <div key={at} className="value">
                  <select
                    aria-label="How to combine"
                    value={value.how}
                    onChange={(event) => {
                      const how = event.target.value as How;
                      const fits = how === "different" || how === "min" || how === "max" ? names() : numbers;
                      const column = how === "count" ? "" : fits.includes(value.column) ? value.column : (fits[0] ?? "");
                      change1(at, { how, column });
                    }}
                  >
                    {Object.entries(HOW).map(([how, name]) => (
                      <option key={how} value={how} disabled={(how === "sum" || how === "avg") && !numbers.length}>
                        {name}
                      </option>
                    ))}
                  </select>
                  {value.how !== "count" && (
                    <select
                      aria-label="Column"
                      value={value.column}
                      onChange={(event) => change1(at, { ...value, column: event.target.value })}
                    >
                      {/* A chart needs numbers, but the lowest day or name is fine in a table. */}
                      {(value.how === "different" || type === "table" || type === "counter"
                        ? value.how === "sum" || value.how === "avg"
                          ? numbers
                          : names()
                        : numbers
                      ).map((name) => (
                        <option key={name}>{name}</option>
                      ))}
                    </select>
                  )}
                  {values.length > 1 && (
                    <button
                      type="button"
                      className="icon"
                      title="Remove"
                      aria-label="Remove this value"
                      onClick={() => change({ values: choice.values.filter((_, i) => i !== at) })}
                    >
                      <X size={16} />
                    </button>
                  )}
                </div>
              ))}
              {values.length < mostValues(type, choice) && (
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    const free = numbers.find((name) => !values.some((v) => v.how === "sum" && v.column === name));
                    change({ values: [...values, free ? { how: "sum", column: free } : { how: "count", column: "" }] });
                  }}
                >
                  <Plus size={14} /> Add a value
                </button>
              )}
            </fieldset>
          )}
          {rows && type === "table" && (
            <details className="widget-tables">
              <summary>{choice.columns.length ? `${choice.columns.length} columns` : "All columns"}</summary>
              <fieldset>
                {names().map((name) => (
                  <label key={name} className="choice">
                    <input
                      type="checkbox"
                      checked={!choice.columns.length || choice.columns.includes(name)}
                      onChange={(event) => {
                        const now = choice.columns.length ? choice.columns : names();
                        const next = names().filter((n) => (n === name ? event.target.checked : now.includes(n)));
                        change({ columns: next.length === names().length ? [] : next });
                      }}
                    />
                    {name}
                  </label>
                ))}
              </fieldset>
            </details>
          )}
          <div className="pickers">
            {canSplit(type) && (
              <ColumnPicker
                label={SPLITS[type] ?? "A color for each"}
                value={choice.split}
                names={names().filter((name) => name !== choice.group)}
                empty={SPLITS[type] ? undefined : "No split"}
                onChange={(split) => change({ split })}
              />
            )}
            {!rows && type !== "counter" && type !== "map" && !choice.step && !(canSplit(type) && choice.split) && (
              <label className="field">
                <b>Show</b>
                <select value={choice.most} onChange={(event) => change({ most: Number(event.target.value) })}>
                  <option value={0}>All, in order</option>
                  {MOST.map((most) => (
                    <option key={most} value={most}>
                      The {most} highest
                    </option>
                  ))}
                </select>
              </label>
            )}
            {filters.map((filter) => (
              <ColumnPicker
                key={filter.name}
                label={`Filter “${filter.label}” on`}
                value={choice.filters.find((one) => one.name === filter.name)?.column ?? ""}
                names={names(filter.type === "dates" ? "time" : undefined)}
                empty="Not used here"
                onChange={(column) =>
                  change({
                    filters: [
                      ...choice.filters.filter((one) => one.name !== filter.name),
                      ...(column ? [{ name: filter.name, type: filter.type, column }] : []),
                    ],
                  })
                }
              />
            ))}
          </div>
        </>
      )}
    </>
  );
}
