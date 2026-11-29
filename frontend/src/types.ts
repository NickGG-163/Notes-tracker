export type Project = {
  parent_id: string | null;
  id: string;
  name: string;
  description: string;
  version: number;
};
export type Source = {
  id: string;
  kind: string;
  title: string;
  url: string | null;
  content: string;
  filename: string | null;
  has_file: boolean;
};
export type Item = {
  id: string;
  kind: "task" | "note";
  title: string;
  body: string;
  project_id: string | null;
  status: "todo" | "in_progress" | "done" | null;
  priority: "high" | "medium" | "low" | null;
  planned_date: string | null;
  deadline: string | null;
  deleted_at: string | null;
  version: number;
  sources: Source[];
};
export type Result = {
  records: Item[];
  projects: Project[];
  deleted_ids: string[];
};

declare global {
  interface Window {
    Telegram?: {
      WebApp: {
        initData: string;
        ready(): void;
        expand(): void;
        colorScheme?: string;
        openTelegramLink?(url: string): void;
      };
    };
  }
}
