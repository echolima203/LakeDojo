import { Plus, Trash2, X } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router";
import { api, messageOf, type User } from "./api";
import { useData } from "./data";
import { Memories } from "./memory";
import { DeleteDialog, Dialog, ErrorText, Field, Form } from "./ui";

export type Skill = { id: number; name: string; description: string; steps: string; for_everyone: boolean };

/** What people here teach Shifu. */
export function SkillsPage({ user }: { user: User }) {
  const instructions = useData<{ everyone: string; mine: string }>("/shifu/instructions");
  const skills = useData<Skill[]>("/shifu/skills");
  const [dialog, setDialog] = useState<{ edit?: Skill } | { delete: Skill }>();
  const isAdmin = user.role === "admin";
  const close = (changed: boolean) => {
    setDialog(undefined);
    if (changed) skills.reload();
  };
  const all = skills.data ?? [];
  return (
    <section>
      <p className="path">
        <Link to="/shifu">Shifu</Link>
      </p>
      <h1>Instructions, skills and memory</h1>
      <p className="muted">
        Shifu gets these with your questions, so don't put passwords in them. They never give it more rights than you have.
      </p>
      <ErrorText>{instructions.error}</ErrorText>
      {instructions.data && (
        <div className="instructions">
          <InstructionsForm
            title="Your instructions"
            hint="Only for your own questions."
            placeholder="Answer in French. I work in sales, so explain technical words."
            text={instructions.data.mine}
          />
          {isAdmin ? (
            <InstructionsForm
              title="Instructions for everyone"
              hint="For the questions of all people here. Everyone can read them."
              placeholder="Our year starts in April. Amounts are in euros, without tax."
              text={instructions.data.everyone}
              forEveryone
            />
          ) : (
            instructions.data.everyone && (
              <div>
                <h2>Instructions for everyone</h2>
                <p className="kept">{instructions.data.everyone}</p>
              </div>
            )
          )}
        </div>
      )}
      <Memories user={user} />
      <div className="title-row section">
        <h2>Skills</h2>
        <button onClick={() => setDialog({})}>
          <Plus size={18} /> New skill
        </button>
      </div>
      <p className="muted">
        A skill says step by step how to do something. Shifu uses it when it fits, or when you choose it with / in a
        question.
      </p>
      <ErrorText>{skills.error}</ErrorText>
      {skills.data && all.length === 0 && <p>There are no skills yet.</p>}
      {all.length > 0 && (
        <ul className="card skills">
          {all.map((skill) => {
            const mayChange = isAdmin || !skill.for_everyone;
            return (
              <li key={skill.id}>
                <div>
                  <button className="link" onClick={() => setDialog({ edit: skill })}>
                    {skill.name}
                  </button>
                  <p className="muted">{skill.description}</p>
                </div>
                <span className="tag">{skill.for_everyone ? "Everyone" : "Only you"}</span>
                {mayChange && (
                  <button
                    className="icon"
                    title="Delete skill"
                    aria-label={`Delete ${skill.name}`}
                    onClick={() => setDialog({ delete: skill })}
                  >
                    <Trash2 size={16} />
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {dialog &&
        ("delete" in dialog ? (
          <DeleteDialog what={dialog.delete.name} path={`/shifu/skills/${dialog.delete.id}`} onDone={close} />
        ) : dialog.edit?.for_everyone && !isAdmin ? (
          <Dialog title={dialog.edit.name} onClose={() => close(false)}>
            <p>{dialog.edit.description}</p>
            <p className="kept">{dialog.edit.steps}</p>
            <div className="actions">
              <button onClick={() => close(false)}>Close</button>
            </div>
          </Dialog>
        ) : (
          <SkillDialog skill={dialog.edit} isAdmin={isAdmin} onDone={close} />
        ))}
    </section>
  );
}

function InstructionsForm({
  title,
  hint,
  placeholder,
  text: saved,
  forEveryone = false,
}: {
  title: string;
  hint: string;
  placeholder: string;
  text: string;
  forEveryone?: boolean;
}) {
  const [text, setText] = useState(saved);
  const [kept, setKept] = useState(saved);
  const [error, setError] = useState("");

  async function save(event: FormEvent) {
    event.preventDefault();
    setError("");
    try {
      await api("/shifu/instructions", "PUT", { text, for_everyone: forEveryone });
      setKept(text);
    } catch (e) {
      setError(messageOf(e));
    }
  }

  const id = forEveryone ? "for-everyone" : "for-me";
  return (
    <form onSubmit={save}>
      <h2>
        <label htmlFor={id}>{title}</label>
      </h2>
      <textarea
        id={id}
        className="long"
        rows={5}
        maxLength={5_000}
        placeholder={placeholder}
        aria-describedby={`${id}-hint`}
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <ErrorText>{error}</ErrorText>
      <div className="title-row">
        <small id={`${id}-hint`} className="muted">
          {hint}
        </small>
        <button className="primary" disabled={text === kept}>
          {text === kept && text ? "Saved" : "Save"}
        </button>
      </div>
    </form>
  );
}

function SkillDialog({ skill, isAdmin, onDone }: { skill?: Skill; isAdmin: boolean; onDone: (changed: boolean) => void }) {
  return (
    <Dialog title={skill ? "Change skill" : "New skill"} onClose={() => onDone(false)}>
      <Form
        submit="Save"
        onCancel={() => onDone(false)}
        action={async (values) => {
          const body = {
            name: values.name,
            description: values.description,
            steps: values.steps,
            for_everyone: values.for_everyone === "on",
          };
          await (skill ? api(`/shifu/skills/${skill.id}`, "PUT", body) : api("/shifu/skills", "POST", body));
          onDone(true);
        }}
      >
        <Field label="Name" name="name" defaultValue={skill?.name} placeholder="Weekly report" maxLength={80} required />
        <Field
          label="When to use it"
          name="description"
          defaultValue={skill?.description}
          placeholder="For the sales report of each Monday"
          hint="Shifu uses this to decide whether the skill fits a question."
          maxLength={200}
          required
        />
        <div className="field">
          <label htmlFor="steps">What Shifu should do</label>
          <textarea
            id="steps"
            name="steps"
            className="long"
            rows={10}
            maxLength={20_000}
            defaultValue={skill?.steps}
            placeholder={"1. Compare the sales of last week with the week before.\n2. Name the three cities that changed most."}
            required
          />
        </div>
        {isAdmin && (
          <label className="choice">
            <input type="checkbox" name="for_everyone" defaultChecked={skill?.for_everyone} />
            <span>For everyone</span>
          </label>
        )}
      </Form>
    </Dialog>
  );
}

/** The skill for the next question. */
export function useSkill(before?: Skill) {
  const [skill, setSkill] = useState(before);
  const [choosing, setChoosing] = useState(false);
  return {
    skill,
    clear: () => setSkill(undefined),
    choose: () => setChoosing(true),
    chosen: (
      <>
        {skill && (
          <p className="chosen-skill">
            Skill: <strong>{skill.name}</strong>
            <button
              type="button"
              className="icon"
              title="Remove"
              aria-label={`Remove ${skill.name}`}
              onClick={() => setSkill(undefined)}
            >
              <X size={14} />
            </button>
          </p>
        )}
        {choosing && (
          <SkillPicker
            onDone={(picked) => {
              setChoosing(false);
              if (picked) setSkill(picked);
            }}
          />
        )}
      </>
    ),
  };
}

function SkillPicker({ onDone }: { onDone: (skill?: Skill) => void }) {
  const { data, error } = useData<Skill[]>("/shifu/skills");
  return (
    <Dialog title="Use a skill" onClose={() => onDone()}>
      <ErrorText>{error}</ErrorText>
      {data?.length === 0 && <p>There are no skills yet.</p>}
      <ul className="skills">
        {data?.map((skill) => (
          <li key={skill.id}>
            <button type="button" className="pick" onClick={() => onDone(skill)}>
              <strong>{skill.name}</strong>
              <small className="muted">{skill.description}</small>
            </button>
          </li>
        ))}
      </ul>
      <div className="actions">
        <Link to="/shifu/skills" className="button" onClick={() => onDone()}>
          Change skills
        </Link>
        <button type="button" onClick={() => onDone()}>
          Cancel
        </button>
      </div>
    </Dialog>
  );
}
