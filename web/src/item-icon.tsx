import { AppWindow, BookOpen, ChartColumn, FileCode2, Send } from "lucide-react";
import type { Item } from "./data";

const ICONS = { query: FileCode2, notebook: BookOpen, dashboard: ChartColumn, app: AppWindow, send: Send };

export function ItemIcon({ kind }: { kind?: Item["kind"] | "send" | null }) {
  const Icon = ICONS[kind ?? "query"];
  return <Icon size={18} />;
}
