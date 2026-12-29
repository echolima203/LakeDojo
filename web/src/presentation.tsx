import { ChartColumn, ChartLine, Hash, Presentation, Table2 } from "lucide-react";
import { useState } from "react";
import { api, messageOf } from "./api";
import { saveFile } from "./results";
import { ErrorText } from "./ui";

/** A PowerPoint file that Shifu proposed. LakeDojo only makes it when the person asks for it here. */
export type ProposedPresentation = {
  type: "presentation";
  id: string;
  title: string;
  slides: { title: string; text: string[]; show: "nothing" | "numbers" | "bar" | "line" | "table"; sql: string }[];
};

const SHOWN = {
  numbers: { name: "Large numbers", icon: Hash },
  bar: { name: "Bar chart", icon: ChartColumn },
  line: { name: "Line chart", icon: ChartLine },
  table: { name: "Table", icon: Table2 },
};

export function PresentationCard({
  proposal: { id, title, slides },
  question,
  ready,
}: {
  proposal: ProposedPresentation;
  question: number;
  /** The answer it belongs to is complete. */
  ready: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function make() {
    setBusy(true);
    setError("");
    try {
      saveFile(await api<Blob>(`/shifu/questions/${question}/presentations/${id}`, "POST"), `${title}.pptx`);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card query" aria-label={`Presentation: ${title}`}>
      <h3 className="with-icon">
        <Presentation size={18} /> {title}
      </h3>
      <ol className="outline">
        {slides.map((slide, i) => {
          const shown = slide.show === "nothing" ? undefined : SHOWN[slide.show];
          return (
            <li key={i}>
              <strong>{slide.title}</strong>
              {slide.text.map((text, n) => (
                <p key={n}>{text}</p>
              ))}
              {shown && (
                <details>
                  <summary className="muted">
                    <shown.icon size={14} /> {shown.name}
                  </summary>
                  <pre>{slide.sql}</pre>
                </details>
              )}
            </li>
          );
        })}
      </ol>
      <ErrorText>{error}</ErrorText>
      <div className="buttons">
        <button className="primary" disabled={busy || !ready} onClick={make}>
          {busy ? "Making the file…" : "Make the PowerPoint file"}
        </button>
      </div>
      <small className="muted">
        LakeDojo reads your tables again for the numbers and charts. To change something, tell Shifu.
      </small>
    </section>
  );
}
