import { Check, ExternalLink, Plus } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { api, messageOf, type User } from "./api";
import { type Schema, useData } from "./data";
import { formatRows } from "./results";
import { ErrorText } from "./ui";

type Sample = {
  id: string;
  title: string;
  about: string;
  rows: number;
  megabytes: number;
  source: string;
  source_url: string;
  license: string;
  example: string;
};

type TableName = { kind: string; name: string; of?: string };

const HOME = "samples";
const loadTables = async () => (await api<TableName[]>("/names")).filter((name) => name.kind === "table");

/** Free public data, for people who want to try LakeDojo before they bring their own. */
export function SamplesPage({ user }: { user: User }) {
  const { data: samples, error } = useData<Sample[]>("/samples");
  const { data: schemas } = useData<Schema[]>("/schemas");
  const [schema, setSchema] = useState(HOME);
  const [tables, setTables] = useState<TableName[]>([]);
  useEffect(() => void loadTables().then(setTables, () => {}), []);
  const writable = (schemas ?? []).filter((schema) => schema.access !== "read").map((schema) => schema.name);
  const names = [...new Set([HOME, ...writable])];
  return (
    <>
      <nav className="path" aria-label="Path">
        <Link to="/catalog">Catalog</Link>
      </nav>
      <h1>Sample data</h1>
      <p className="muted about">Free public tables to try things with. LakeDojo downloads them from GitHub.</p>
      <ErrorText>{error}</ErrorText>
      {user.role === "viewer" ? (
        <p>Only editors and admins can add tables.</p>
      ) : (
        schemas &&
        samples && (
          <>
            <p className="filter-box samples-schema">
              <label>
                Put them in the schema
                <select value={schema} onChange={(event) => setSchema(event.target.value)}>
                  {names.map((name) => (
                    <option key={name} value={name}>
                      {name}
                      {!writable.includes(name) && " (new)"}
                    </option>
                  ))}
                </select>
              </label>
            </p>
            <div className="samples">
              {samples.map((sample) => (
                <SampleCard
                  key={`${schema}.${sample.id}`}
                  sample={sample}
                  schema={schema}
                  added={tables.some((table) => table.of === schema && table.name === sample.id)}
                  onAdded={async () => setTables(await loadTables())}
                />
              ))}
            </div>
          </>
        )
      )}
    </>
  );
}

function SampleCard({
  sample,
  schema,
  added,
  onAdded,
}: {
  sample: Sample;
  schema: string;
  added: boolean;
  onAdded: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function add() {
    setBusy(true);
    setError("");
    try {
      await api(`/samples/${sample.id}`, "POST", { schema_name: schema });
      await onAdded();
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="card sample" aria-label={sample.title}>
      <h2>{sample.title}</h2>
      <p>{sample.about}</p>
      <small className="muted">
        {formatRows(sample.rows)} · {sample.license} ·{" "}
        <a href={sample.source_url} target="_blank" rel="noreferrer">
          {sample.source} <ExternalLink size={12} />
        </a>
      </small>
      <ErrorText>{error}</ErrorText>
      <div className="buttons">
        {added ? (
          <>
            <Link className="button" to={`/catalog/${schema}/tables/${sample.id}`}>
              <Check size={16} /> Open the table
            </Link>
            <Link className="button" to="/sql" state={{ text: sample.example.replace("{table}", `${schema}.${sample.id}`) }}>
              Try a query
            </Link>
          </>
        ) : (
          <button className="primary" onClick={add} disabled={busy} aria-label={`Add ${sample.title}`}>
            <Plus size={16} /> {busy ? "Downloading…" : "Add"}
          </button>
        )}
      </div>
    </section>
  );
}
