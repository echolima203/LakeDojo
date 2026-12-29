import { AppWindow, BookOpen, ChartColumn, FileCode2 } from "lucide-react";
import type { Item } from "./data";

const ICONS = { query: FileCode2, notebook: BookOpen, dashboard: ChartColumn, app: AppWindow };

export function ItemIcon({ kind }: { kind?: Item["kind"] | null }) {
  const Icon = ICONS[kind ?? "query"];
  return <Icon size={18} />;
}
