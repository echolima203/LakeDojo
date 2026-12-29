import { FileText, Paperclip, Table2, X } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router";
import { api, linkHere, messageOf } from "./api";
import { type Schema, useData } from "./data";
import { bringFile } from "./new-table";
import { Dialog, ErrorText } from "./ui";

export type ShifuFile = { id: string; name: string; media_type: string };

/** What the settings of Shifu allow. */
export type FileRules = {
  files: boolean;
  share_values: boolean;
  /** Who gets what is sent, such as "Anthropic". */
  sent_to: string;
  reads: { pdf: boolean; images: boolean };
};

const PER_QUESTION = 5;
const TEXT = "text/*,.sql,.py,.rs,.md,.json,.log,.csv,.xlsx,.xls,.ods,.parquet";

/** The files for the next question. They wait on the server until it is sent. */
export function useFiles(rules: FileRules, before: ShifuFile[] = []) {
  const [files, setFiles] = useState<ShifuFile[]>(before);
  const [adding, setAdding] = useState(0);
  const [error, setError] = useState("");
  const [table, setTable] = useState<File>();

  async function send(file: File) {
    setAdding((n) => n + 1);
    try {
      const added = await api<ShifuFile>(`/shifu/files?${new URLSearchParams({ name: file.name })}`, "POST", file);
      setFiles((all) => [...all, added]);
    } catch (e) {
      setError(`${file.name}: ${messageOf(e)}`);
    } finally {
      setAdding((n) => n - 1);
    }
  }

  function add(chosen: Iterable<File>) {
    if (!rules.files) return;
    setError("");
    const all = [...chosen];
    const room = PER_QUESTION - files.length - adding;
    if (all.length > room) setError(`You can send ${PER_QUESTION} files with a question.`);
    for (const file of all.slice(0, room)) {
      if (/\.(csv|tsv|xlsx|xlsm|xlsb|xls|ods|parquet)$/i.test(file.name)) setTable(file);
      else send(file);
    }
  }

  return {
    ids: files.map((file) => file.id),
    files,
    busy: adding > 0,
    add,
    clear: () => setFiles([]),
    button: rules.files && (
      <label className="button icon attach" title="Attach a file">
        <Paperclip size={18} />
        <input
          type="file"
          multiple
          accept={rules.reads.pdf ? undefined : `${rules.reads.images ? "image/*," : ""}${TEXT}`}
          className="hidden"
          aria-label="Attach a file"
          onChange={(e) => {
            const chosen = [...(e.target.files ?? [])];
            e.target.value = "";
            add(chosen);
          }}
        />
      </label>
    ),
    waiting: (files.length > 0 || adding > 0 || error || table) && (
      <div className="attached">
        <ErrorText>{error}</ErrorText>
        <FileList
          files={files}
          onRemove={(file) => {
            setFiles(files.filter((other) => other !== file));
            api(`/shifu/files/${file.id}`, "DELETE").catch(() => {});
          }}
        />
        {adding > 0 && (
          <p className="muted" role="status">
            Adding…
          </p>
        )}
        {files.length > 0 && (
          <p>
            <strong>When you send this, {rules.sent_to} gets {files.length === 1 ? "this file" : "these files"}</strong>, and
            again with each later question in this chat. That also adds to the cost.
          </p>
        )}
        {table && (
          <TableDialog
            file={table}
            sendTo={rules.share_values && /\.[ct]sv$/i.test(table.name) ? rules.sent_to : undefined}
            onDone={(sendIt) => {
              setTable(undefined);
              if (sendIt) send(table);
            }}
          />
        )}
      </div>
    ),
  };
}

export function FileList({ files, onRemove }: { files: ShifuFile[]; onRemove?: (file: ShifuFile) => void }) {
  if (!files.length) return null;
  return (
    <ul className="file-list">
      {files.map((file) => (
        <li key={file.id}>
          <a href={linkHere(`/api/shifu/files/${file.id}`)} download={file.name} title={file.name}>
            {file.media_type.startsWith("image/") ? (
              <img src={linkHere(`/api/shifu/files/${file.id}`)} alt={file.name} />
            ) : (
              <>
                <FileText size={16} /> <span>{file.name}</span>
              </>
            )}
          </a>
          {onRemove && (
            <button type="button" className="icon" title="Remove" aria-label={`Remove ${file.name}`} onClick={() => onRemove(file)}>
              <X size={14} />
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}

/** Rows are more useful in a table, where Shifu can count them, than in a chat. */
function TableDialog({ file, sendTo, onDone }: { file: File; sendTo?: string; onDone: (send?: boolean) => void }) {
  const { data, error } = useData<Schema[]>("/schemas");
  const navigate = useNavigate();
  const usable = data?.filter((schema) => schema.access !== "read") ?? [];
  const [picked, setPicked] = useState("");
  const schema = picked || usable[0]?.name;
  return (
    <Dialog title={`Make a table of ${file.name}`} onClose={() => onDone()}>
      <p>
        Shifu can count, filter and compare the rows of a table. Its rows stay in LakeDojo
        {sendTo ? ", except for the first 50 of each result." : "."}
      </p>
      <ErrorText>{error}</ErrorText>
      {usable.length > 0 ? (
        <label className="field">
          <b>Into the schema</b>
          <select value={schema} onChange={(e) => setPicked(e.target.value)}>
            {usable.map((one) => (
              <option key={one.name}>{one.name}</option>
            ))}
          </select>
        </label>
      ) : (
        data && <p>You need a schema that you can change. An admin or editor can make one in the catalog.</p>
      )}
      <div className="actions">
        <button type="button" onClick={() => onDone()}>
          Cancel
        </button>
        {sendTo && (
          <button type="button" onClick={() => onDone(true)}>
            Send the rows to {sendTo}
          </button>
        )}
        <button
          type="button"
          className="primary"
          disabled={!schema}
          onClick={() => {
            bringFile(file);
            onDone();
            navigate(`/catalog/${schema}/new-table`);
          }}
        >
          <Table2 size={18} /> Make a table
        </button>
      </div>
    </Dialog>
  );
}
