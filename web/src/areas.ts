import { AppWindow, BellRing, BookOpen, Bot, Cable, CalendarClock, ChartColumn, Database, FolderClosed, SquareTerminal } from "lucide-react";
import type { ComponentType } from "react";
import { ShifuFace } from "./ui";

export type Area = {
  path: string;
  name: string;
  icon: ComponentType<{ size?: number }>;
};

/** The areas, in sidebar order. */
export const areas: Area[] = [
  {
    path: "/workspace",
    name: "Workspace",
    icon: FolderClosed,
  },
  {
    path: "/catalog",
    name: "Catalog",
    icon: Database,
  },
  {
    path: "/connections",
    name: "Connections",
    icon: Cable,
  },
  {
    path: "/ai-models",
    name: "AI models",
    icon: Bot,
  },
  {
    path: "/sql",
    name: "SQL editor",
    icon: SquareTerminal,
  },
  {
    path: "/notebooks",
    name: "Notebooks",
    icon: BookOpen,
  },
  {
    path: "/dashboards",
    name: "Dashboards",
    icon: ChartColumn,
  },
  {
    path: "/apps",
    name: "Apps",
    icon: AppWindow,
  },
  {
    path: "/jobs",
    name: "Jobs",
    icon: CalendarClock,
  },
  {
    path: "/alerts",
    name: "Alerts",
    icon: BellRing,
  },
  {
    path: "/shifu",
    name: "Shifu",
    icon: ShifuFace,
  },
];
