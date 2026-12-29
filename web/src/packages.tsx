import { type ReactNode, useState } from "react";
import { api } from "./api";
import { useData } from "./data";
import { ErrorText, Field, Form } from "./ui";

type Settings = { allow: "all" | "listed" | "none"; listed: string[] };
type Choices = Record<Settings["allow"], [name: string, about: string]>;

/** Admins decide which Python packages people can add to their notebooks, and which sites these can call. */
export function PackagesPage() {
  const packages = useData<Settings>("/packages/settings");
  const web = useData<Settings>("/web-access/settings");
  return (
    <>
      <div className="title-row">
        <h1>Packages and web</h1>
      </div>
      <ErrorText>{packages.error || web.error}</ErrorText>
      {packages.data && (
        <Allowed
          path="/packages/settings"
          settings={packages.data}
          title="Python packages"
          about={
            <>
              A Python cell can start with a line such as <code>%pip install plotly</code>. LakeDojo then downloads that
              package from PyPI for this notebook.
            </>
          }
          question="What can people add?"
          choices={{
            all: ["Every package on PyPI", "As in Databricks. Anyone can publish on PyPI, so check a name first."],
            listed: ["Only packages on a list", "Other packages that these need come along with them."],
            none: ["Nothing", "People only have the packages that come with LakeDojo."],
          }}
          label="Allowed packages"
          hint="Names, with a comma between them. Such as lightgbm, plotly"
        />
      )}
      {web.data && (
        <Allowed
          path="/web-access/settings"
          settings={web.data}
          title="Web addresses"
          about="Python in a notebook can call an API or load a file from the web. LakeDojo passes these calls on. Private networks and LakeDojo’s own services always stay closed."
          question="What can notebooks call?"
          choices={{
            all: [
              "Every public site",
              "As in Databricks. A notebook can then send data anywhere, also when someone else wrote it.",
            ],
            listed: ["Only sites on a list", "When a cell asks for another site, you can allow it right there."],
            none: ["Nothing", "Data can only come in through files, tables and connections."],
          }}
          label="Allowed sites"
          hint="Names, with a comma between them. Such as api.open-meteo.com, or *.example.com for everything under it"
        />
      )}
    </>
  );
}

function Allowed({
  path,
  settings,
  title,
  about,
  question,
  choices,
  label,
  hint,
}: {
  path: string;
  settings: Settings;
  title: string;
  about: ReactNode;
  question: string;
  choices: Choices;
  label: string;
  hint: string;
}) {
  const [allow, setAllow] = useState(settings.allow);
  const [saved, setSaved] = useState(false);
  return (
    <section className="allowed">
      <h2>{title}</h2>
      <p className="muted about">{about}</p>
      <div className="card pad">
        <Form
          submit="Save"
          action={async ({ listed }) => {
            setSaved(false);
            const names = listed === undefined ? settings.listed : listed.split(/[\s,]+/).filter(Boolean);
            await api(path, "PUT", { allow, listed: names });
            setSaved(true);
          }}
        >
          <fieldset>
            <legend>{question}</legend>
            {(["all", "listed", "none"] as const).map((value) => (
              <label key={value} className="choice">
                <input
                  type="radio"
                  name="allow"
                  value={value}
                  checked={allow === value}
                  onChange={() => {
                    setAllow(value);
                    setSaved(false);
                  }}
                />
                <span>
                  {choices[value][0]}
                  <small className="muted">{choices[value][1]}</small>
                </span>
              </label>
            ))}
          </fieldset>
          {allow === "listed" && (
            <Field label={label} name="listed" defaultValue={settings.listed.join(", ")} hint={hint} autoComplete="off" />
          )}
          {saved && <p role="status">Saved.</p>}
        </Form>
      </div>
    </section>
  );
}
