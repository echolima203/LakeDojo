import { FileUp } from "lucide-react";
import { type DragEvent, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, messageOf } from "./api";
import { Rows } from "./catalog";
import { type Column, NAME_HINT, NAME_RULES, suggestName, type Table } from "./data";
import { ErrorText, Field, Form } from "./ui";

type Preview = {
  upload_id: string;
  types: string[];
  /** Only for a workbook. */
  sheets: string[];
  columns: Column[];
  rows: Table["rows"];
};

let brought: File | undefined;
/** For a file that was chosen somewhere else. Go to this page after it. */
export function bringFile(file: File) {
  brought = file;
}

/** Two steps on one page: choose a file, then check the columns and create the table. */
export function NewTablePage() {
  const { schema = "" } = useParams();
  const [file, setFile] = useState<File>();
  const [preview, setPreview] = useState<Preview>();
  const [columns, setColumns] = useState<Column[]>([]);
  const [sheet, setSheet] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const navigate = useNavigate();

  async function read(chosen?: File) {
    if (!chosen || busy) return;
    setFile(chosen);
    setError("");
    setBusy(true);
    try {
      const result = await api<Preview>(`/uploads?${new URLSearchParams({ name: chosen.name })}`, "POST", chosen);
      setPreview(result);
      setColumns(result.columns);
      setSheet(result.sheets[0]);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }

  async function openSheet(name: string) {
    if (!preview) return;
    setError("");
    setBusy(true);
    try {
      const params = new URLSearchParams({ sheet: name });
      const result = await api<Partial<Preview>>(`/uploads/${preview.upload_id}?${params}`);
      setPreview({ ...preview, ...result });
      setColumns(result.columns!);
      setSheet(name);
    } catch (e) {
      setError(`${name}: ${messageOf(e)}`);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    read(brought);
    brought = undefined;
  }, []);

  function drop(event: DragEvent) {
    event.preventDefault();
    read(event.dataTransfer.files[0]);
  }

  const setColumn = (index: number, change: Partial<Column>) =>
    setColumns(columns.map((column, i) => (i === index ? { ...column, ...change } : column)));

  return (
    <>
      <p className="path">
        <Link to="/catalog">Catalog</Link> / <Link to={`/catalog/${schema}`}>{schema}</Link>
      </p>
      <h1>New table from a file</h1>
      {!preview && (
        <>
          <label className="card drop" onDragOver={(e) => e.preventDefault()} onDrop={drop}>
            <FileUp size={32} />
            <strong>{busy ? `Reading ${file?.name}…` : "Choose a file or drop it here"}</strong>
            <span className="muted">CSV, Excel, Parquet or JSON. In CSV and Excel, the first row must hold the column names.</span>
            <input
              type="file"
              accept=".csv,.tsv,.txt,text/csv,.xlsx,.xlsm,.xlsb,.xls,.ods,.parquet,.json,.jsonl,.ndjson"
              className="hidden"
              disabled={busy}
              onChange={(e) => {
                const chosen = e.target.files?.[0];
                e.target.value = "";
                read(chosen);
              }}
            />
          </label>
          {error && (
            <p role="alert" className="error note">
              {error}
            </p>
          )}
        </>
      )}
      {preview && file && (
        <Form
          submit="Create table"
          onCancel={() => navigate(`/catalog/${schema}`)}
          action={async ({ name, description }) => {
            await api(`/schemas/${schema}/tables`, "POST", {
              upload_id: preview.upload_id,
              name,
              description,
              columns,
              sheet,
            });
            navigate(`/catalog/${schema}/tables/${name}`);
          }}
        >
          <div className="pair">
            <Field
              label="Table name"
              name="name"
              defaultValue={suggestName(file.name)}
              hint={NAME_HINT}
              autoComplete="off"
              required
              {...NAME_RULES}
            />
            <Field label="Description (optional)" name="description" maxLength={2000} autoComplete="off" />
          </div>
          {preview.sheets.length > 1 && (
            <div className="field sheet">
              <label htmlFor="sheet">Sheet</label>
              <select id="sheet" value={sheet} disabled={busy} onChange={(e) => openSheet(e.target.value)}>
                {preview.sheets.map((name) => (
                  <option key={name}>{name}</option>
                ))}
              </select>
              <ErrorText>{error}</ErrorText>
            </div>
          )}
          <div>
            <h2>Check the columns</h2>
            <p className="muted">
              These are the first rows of {file.name}. Change a name or type if the guess is wrong.
            </p>
          </div>
          <div className="card table data">
            <table>
              <thead>
                <tr>
                  {columns.map((column, i) => (
                    <th key={i}>
                      <input
                        aria-label={`Name of column ${i + 1}`}
                        value={column.name}
                        maxLength={200}
                        required
                        onChange={(e) => setColumn(i, { name: e.target.value })}
                      />
                      <select
                        aria-label={`Type of column ${i + 1}`}
                        value={column.type}
                        onChange={(e) => setColumn(i, { type: e.target.value })}
                      >
                        {preview.types.map((type) => (
                          <option key={type}>{type}</option>
                        ))}
                      </select>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                <Rows rows={preview.rows} columns={preview.columns} />
              </tbody>
            </table>
          </div>
        </Form>
      )}
    </>
  );
}
