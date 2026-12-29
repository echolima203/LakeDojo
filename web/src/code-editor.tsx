import { closeCompletion } from "@codemirror/autocomplete";
import { css } from "@codemirror/lang-css";
import { html } from "@codemirror/lang-html";
import { javascript } from "@codemirror/lang-javascript";
import { python } from "@codemirror/lang-python";
import { rust } from "@codemirror/lang-rust";
import { PostgreSQL, sql, type SQLNamespace } from "@codemirror/lang-sql";
import { HighlightStyle, indentUnit, syntaxHighlighting } from "@codemirror/language";
import { indentWithTab } from "@codemirror/commands";
import { unifiedMergeView } from "@codemirror/merge";
import { Compartment, EditorState, Prec } from "@codemirror/state";
import { EditorView, keymap, lineNumbers } from "@codemirror/view";
import { tags } from "@lezer/highlight";
import { basicSetup } from "codemirror";
import { type Ref, useEffect, useImperativeHandle, useRef } from "react";

export type Language = "sql" | "python" | "rust" | "html" | "css" | "javascript" | "text";
const NAMES: Record<Language, string> = {
  sql: "SQL",
  python: "Python",
  rust: "Rust",
  html: "HTML",
  css: "CSS",
  javascript: "JavaScript",
  text: "Text",
};
const OTHERS = { python, rust, html, css, javascript, text: () => [] };
const TWO_SPACES = new Set<Language>(["sql", "html", "css", "javascript"]);

export type Editor = {
  /** The selected text, or all of it when nothing is selected. */
  toRun: () => string;
  replaceAll: (text: string) => void;
  insert: (text: string) => void;
  /** Adds text at the end and selects it, so that Run runs only that part. */
  append: (text: string) => void;
};

const theme = EditorView.theme({
  "&": { height: "100%", fontSize: "14px", backgroundColor: "var(--surface)", color: "var(--text)" },
  "&.cm-focused": { outline: "none" },
  ".cm-scroller": { fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace", lineHeight: "1.6" },
  ".cm-content": { caretColor: "var(--text)", padding: "0.6rem 0" },
  ".cm-cursor": { borderLeftColor: "var(--text)" },
  ".cm-gutters": { backgroundColor: "var(--surface)", color: "var(--muted)", border: "none" },
  ".cm-activeLine, .cm-activeLineGutter": { backgroundColor: "transparent" },
  "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground": {
    backgroundColor: "light-dark(#cfe0f5, #2f4560) !important",
  },
  ".cm-tooltip, .cm-panels": {
    backgroundColor: "var(--surface)",
    color: "var(--text)",
    borderColor: "var(--line)",
  },
  ".cm-tooltip-autocomplete ul li[aria-selected]": { backgroundColor: "var(--selected)", color: "var(--text)" },
  ".cm-matchingBracket, &.cm-focused .cm-matchingBracket": { backgroundColor: "var(--selected)" },
});

const colors = HighlightStyle.define([
  { tag: tags.keyword, color: "light-dark(#0b57a4, #8fc1ff)", fontWeight: "600" },
  { tag: [tags.string, tags.special(tags.string)], color: "light-dark(#1d6b3a, #8fd6a5)" },
  { tag: [tags.number, tags.bool, tags.null], color: "light-dark(#94430b, #f2b27f)" },
  { tag: [tags.tagName, tags.typeName], color: "light-dark(#0b57a4, #8fc1ff)" },
  { tag: tags.comment, color: "var(--muted)", fontStyle: "italic" },
]);

export function CodeEditor({
  ref,
  initial,
  language = "sql",
  tables,
  grow,
  autoFocus,
  onChange,
  onRun,
  onSave,
}: {
  ref: Ref<Editor>;
  initial: string;
  language?: Language;
  /** Names offered while typing. */
  tables?: SQLNamespace;
  /** As tall as its text, instead of a fixed box that scrolls. */
  grow?: boolean;
  autoFocus?: boolean;
  onChange: (text: string) => void;
  onRun?: () => void;
  onSave: () => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView>(null);
  const syntax = useRef(new Compartment());
  const latest = useRef({ onChange, onRun, onSave });
  latest.current = { onChange, onRun, onSave };

  useEffect(() => {
    // Inside a shadow root the editor can add its styles without weakening the page's security rules.
    const root = host.current!.shadowRoot ?? host.current!.attachShadow({ mode: "open" });
    const editor = new EditorView({
      doc: initial,
      parent: root,
      root,
      extensions: [
        Prec.highest(
          keymap.of([
            { key: "Mod-Enter", run: () => (latest.current.onRun?.(), !!latest.current.onRun) },
            { key: "Shift-Enter", run: () => (latest.current.onRun?.(), !!latest.current.onRun) },
            { key: "Mod-s", preventDefault: true, run: () => (latest.current.onSave(), true) },
          ]),
        ),
        basicSetup,
        syntax.current.of([]),
        theme,
        syntaxHighlighting(colors),
        EditorView.lineWrapping,
        EditorView.contentAttributes.of({ "aria-label": NAMES[language] }),
        indentUnit.of(TWO_SPACES.has(language) ? "  " : "    "),
        keymap.of(language === "sql" ? [] : [indentWithTab]),
        EditorView.updateListener.of((update) => {
          if (update.docChanged) latest.current.onChange(update.state.doc.toString());
        }),
      ],
    });
    view.current = editor;
    if (autoFocus) editor.focus();
    return () => editor.destroy();
    // The editor owns its text after the start.
  }, []);

  useEffect(() => {
    view.current?.dispatch({
      effects: syntax.current.reconfigure(
        language === "sql"
          ? sql({ dialect: PostgreSQL, schema: tables, upperCaseKeywords: true })
          : OTHERS[language](),
      ),
    });
  }, [language, tables]);

  useImperativeHandle(ref, () => ({
    toRun() {
      closeCompletion(view.current!);
      const { state } = view.current!;
      const { from, to } = state.selection.main;
      return from === to ? state.doc.toString() : state.sliceDoc(from, to);
    },
    replaceAll(text) {
      const editor = view.current!;
      editor.dispatch({ changes: { from: 0, to: editor.state.doc.length, insert: text }, selection: { anchor: 0 } });
      editor.focus();
    },
    insert(text) {
      const editor = view.current!;
      editor.dispatch(editor.state.replaceSelection(text));
      editor.focus();
    },
    append(text) {
      const editor = view.current!;
      const end = editor.state.doc.length;
      const gap = editor.state.doc.toString().trim() ? "\n\n" : "";
      editor.dispatch({
        changes: { from: gap ? end : 0, to: end, insert: gap + text },
        selection: gap ? { anchor: end + gap.length, head: end + gap.length + text.length } : { anchor: 0 },
        scrollIntoView: true,
      });
      editor.focus();
    },
  }));

  return <div ref={host} className={grow ? "code grow" : "code"} />;
}

const removed = "light-dark(#fbe9e7, #3f2320)";
const added = "light-dark(#e6f4ea, #1d3525)";
const sign = { display: "inline-block", width: "1.3ch", color: "var(--muted)", userSelect: "none" };
const diffTheme = EditorView.theme({
  ".cm-deletedChunk": { backgroundColor: `${removed} !important`, paddingLeft: "6px" },
  "&.cm-merge-b .cm-changedLine": { backgroundColor: `${added} !important` },
  ".cm-deletedChunk .cm-deletedText": { background: "light-dark(#f3bdb6, #7a3a33) !important" },
  "&.cm-merge-b .cm-changedText": { background: "light-dark(#a9dcb8, #2f6b43) !important" },
  // Not only a color, so that everyone can tell them apart.
  ".cm-line::before": { ...sign, content: '""' },
  ".cm-deletedLine::before": { ...sign, content: '"−"' },
  ".cm-line.cm-changedLine::before": { content: '"+"' },
  ".cm-collapsedLines": { background: "var(--selected) !important", color: "var(--muted) !important" },
});

/** Shows what would change in a cell or a file, with the removed and the added lines. */
export function CodeDiff({
  before,
  after,
  language,
}: {
  /** Left out for a new one. */
  before?: string;
  after: string;
  language: Language;
}) {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const root = host.current!.shadowRoot ?? host.current!.attachShadow({ mode: "open" });
    const view = new EditorView({
      doc: after,
      parent: root,
      root,
      extensions: [
        EditorState.readOnly.of(true),
        EditorView.editable.of(false),
        EditorView.lineWrapping,
        EditorView.contentAttributes.of({ "aria-label": before === undefined ? "Suggested code" : "Suggested change" }),
        lineNumbers(),
        theme,
        syntaxHighlighting(colors),
        language === "sql" ? sql({ dialect: PostgreSQL }) : OTHERS[language](),
        before === undefined
          ? []
          : [
              unifiedMergeView({
                original: before,
                mergeControls: false,
                collapseUnchanged: { margin: 3, minSize: 6 },
              }),
              diffTheme,
            ],
      ],
    });
    return () => view.destroy();
  }, [before, after, language]);
  return <div ref={host} className="code grow" />;
}
