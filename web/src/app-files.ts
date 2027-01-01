import type { Language } from "./code-editor";

export type AppFile = { name: string; text: string };

/** What GET /api/apps says about an app that is online. */
export type Deployed = {
  item_id: number;
  number: number;
  deployed_at: string;
  deployed_by: string;
  /** Whether that person can still sign in. Without them the app can't read tables. */
  active: boolean;
  /** The files are not the ones that people use now. */
  changed: boolean;
};

/** The files that Shifu proposes for the app that is open, or for a new one. */
export type ProposedApp = {
  type: "app";
  id: string;
  /** Of a new app. Empty for changes to the open one. */
  name: string;
  files: AppFile[];
};

/** What a chat beside an app can do with it. */
export type AppActions = {
  files: AppFile[];
  accept: (proposal: ProposedApp) => void;
  /** Left out when the earlier files are not known any more. */
  undo: (proposal: ProposedApp) => (() => void) | undefined;
};

export type AskedApp = { files: AppFile[]; internet: boolean; open?: string; error: string };

const LANGUAGES: Record<string, Language> = {
  py: "python",
  html: "html",
  htm: "html",
  css: "css",
  js: "javascript",
  mjs: "javascript",
  json: "javascript",
  svg: "html",
  sql: "sql",
};
export const languageOf = (name: string): Language => LANGUAGES[name.split(".").pop()!.toLowerCase()] ?? "text";

export const writtenAt = (time: string) =>
  new Date(time).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
