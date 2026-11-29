import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { api, downloadSource, hasSession, mutate } from "./api";
import type { Item, Project, Source } from "./types";
import "./style.css";

const statusNames = {
  todo: "К выполнению",
  in_progress: "В работе",
  done: "Выполнена",
};
const priorities = { high: "Высокий", medium: "Средний", low: "Низкий" };
function projectPath(projects: Project[], id: string): string {
  const names: string[] = [];
  const seen = new Set<string>();
  let current = projects.find((p) => p.id === id);
  while (current && !seen.has(current.id)) {
    seen.add(current.id);
    names.unshift(current.name);
    current = projects.find((p) => p.id === current?.parent_id);
  }
  return names.join(" / ");
}

type View = "task" | "note" | "projects";

function Icon({ name, size = 20 }: { name: string; size?: number }) {
  const shapes: Record<string, ReactNode> = {
    check: <path d="m5 12 4 4L19 6" />,
    plus: <path d="M12 5v14M5 12h14" />,
    note: (
      <>
        <path d="M7 3h8l4 4v14H5V3z" />
        <path d="M14 3v5h5M8 12h8M8 16h6" />
      </>
    ),
    folder: <path d="M3 7V5h7l2 2h9v13H3z" />,
    inbox: (
      <>
        <path d="M4 4h16l2 12v4H2v-4z" />
        <path d="M2 15h6l2 3h4l2-3h6" />
      </>
    ),
    search: (
      <>
        <circle cx="10" cy="10" r="6" />
        <path d="m15 15 5 5" />
      </>
    ),
    close: <path d="m6 6 12 12M6 18 18 6" />,
    arrow: <path d="M7 17 17 7M7 7h10v10" />,
    calendar: (
      <>
        <rect x="3" y="5" width="18" height="16" rx="3" />
        <path d="M3 10h18M8 3v4M16 3v4" />
      </>
    ),
  };
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {shapes[name] || shapes.note}
    </svg>
  );
}

function Modal({
  title,
  children,
  close,
}: {
  title: string;
  children: ReactNode;
  close(): void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  return (
    <dialog
      ref={dialog}
      onCancel={close}
      onClick={(e) => {
        if (e.target === dialog.current) close();
      }}
    >
      <div className="modal-head">
        <h2>{title}</h2>
        <button className="icon-button" aria-label="Закрыть" onClick={close}>
          <Icon name="close" />
        </button>
      </div>
      {children}
    </dialog>
  );
}

function App() {
  const [view, setView] = useState<View>("task");
  const [projects, setProjects] = useState<Project[]>([]);
  const [records, setRecords] = useState<Item[]>([]);
  const [project, setProject] = useState("all");
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [status, setStatus] = useState("unfinished");
  const [priority, setPriority] = useState("");
  const [day, setDay] = useState("");
  const [timezone, setTimezone] = useState("Europe/Moscow");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [undo, setUndo] = useState<Item | null>(null);
  const [editor, setEditor] = useState<Item | "new" | null>(null);
  const [projectEditor, setProjectEditor] = useState<Project | "new" | null>(
    null,
  );
  const [source, setSource] = useState<Source | null>(null);
  const [revision, setRevision] = useState(0);
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);
  const sequence = useRef(0);
  const session = hasSession();
  const today = new Intl.DateTimeFormat("sv-SE", { timeZone: timezone }).format(
    new Date(),
  );

  useEffect(() => {
    window.Telegram?.WebApp.ready();
    window.Telegram?.WebApp.expand();
  }, []);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(query), 250);
    return () => clearTimeout(timer);
  }, [query]);
  useEffect(() => {
    if (session)
      api<{ timezone: string }>("/settings")
        .then((s) => setTimezone(s.timezone))
        .catch(() => {});
  }, [session]);
  useEffect(() => {
    setOffset(0);
  }, [view, project, debounced, status, priority, day]);
  useEffect(() => {
    if (!session) {
      setLoading(false);
      return;
    }
    const current = ++sequence.current;
    setLoading(true);
    const params = new URLSearchParams({
      kind: view === "note" ? "note" : "task",
      status: view === "note" ? "all" : status,
      limit: "50",
      offset: String(offset),
    });
    if (project === "inbox") params.set("inbox", "true");
    else if (project !== "all") params.set("project_id", project);
    if (debounced) params.set("query", debounced);
    if (view === "task" && priority) params.set("priority", priority);
    if (view === "task" && day) params.set("day", day);
    Promise.all([
      api<Project[]>("/projects"),
      api<Item[]>("/records?" + params),
    ])
      .then(([nextProjects, nextRecords]) => {
        if (sequence.current !== current) return;
        setProjects(nextProjects);
        setRecords(nextRecords);
        setMore(nextRecords.length === 50);
        setError("");
      })
      .catch((e) => {
        if (sequence.current === current) setError(e.message);
      })
      .finally(() => {
        if (sequence.current === current) setLoading(false);
      });
  }, [
    session,
    view,
    project,
    debounced,
    status,
    priority,
    day,
    offset,
    revision,
  ]);

  async function perform(work: () => Promise<unknown>, message: string) {
    setBusy(true);
    setError("");
    try {
      await work();
      setNotice(message);
      setRevision((r) => r + 1);
      return true;
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "Не удалось выполнить действие.",
      );
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function openSource(summary: Source) {
    try {
      setSource(await api<Source>(`/sources/${summary.id}`));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Не удалось открыть источник.");
    }
  }

  function resetFilters() {
    setProject("all");
    setStatus("unfinished");
    setPriority("");
    setDay("");
    setQuery("");
  }
  const selectedProject = projects.find((p) => p.id === project);
  const title =
    view === "projects"
      ? "Проекты"
      : view === "note"
        ? "Заметки"
        : day === today
          ? "Сегодня"
          : "Задачи";
  const projectName = (id: string | null) =>
    (id ? projectPath(projects, id) : "") || "Входящие";

  if (!session)
    return (
      <main className="login">
        <div className="brand-icon">
          <Icon name="note" size={28} />
        </div>
        <h1>Заметки и задачи</h1>
        <p>Открой Mini App из своего Telegram-бота.</p>
        <p className="muted">
          Здесь будут твои проекты, задачи и сохранённые материалы.
        </p>
      </main>
    );

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-icon">
            <Icon name="note" />
          </span>
          <span>Мои записи</span>
        </div>
        <nav aria-label="Основная навигация">
          <button
            className={view === "task" ? "nav active" : "nav"}
            onClick={() => setView("task")}
          >
            <Icon name="check" />
            Задачи
          </button>
          <button
            className={view === "note" ? "nav active" : "nav"}
            onClick={() => setView("note")}
          >
            <Icon name="note" />
            Заметки
          </button>
          <button
            className={view === "projects" ? "nav active" : "nav"}
            onClick={() => setView("projects")}
          >
            <Icon name="folder" />
            Проекты
          </button>
        </nav>
        <div className="sidebar-projects">
          <div className="section-label">
            <span>Проекты</span>
            <button
              aria-label="Создать проект"
              className="icon-button"
              onClick={() => setProjectEditor("new")}
            >
              <Icon name="plus" size={17} />
            </button>
          </div>
          <button
            className={
              project === "inbox" ? "project-nav selected" : "project-nav"
            }
            onClick={() => {
              setProject("inbox");
              if (view === "projects") setView("task");
            }}
          >
            <Icon name="inbox" size={18} />
            Входящие
          </button>
          {projects.map((p) => (
            <button
              key={p.id}
              className={
                project === p.id ? "project-nav selected" : "project-nav"
              }
              onClick={() => {
                setProject(p.id);
                if (view === "projects") setView("task");
              }}
            >
              <span className="project-mark" />
              {projectPath(projects, p.id)}
            </button>
          ))}
        </div>
        <div className="sidebar-foot">
          Личное пространство<span>{timezone.replace("_", " ")}</span>
        </div>
      </aside>

      <main className="workspace">
        <header className="page-header">
          <div>
            <p className="eyebrow">
              {selectedProject?.name ||
                (project === "inbox" ? "Входящие" : "Моё пространство")}
            </p>
            <h1>{title}</h1>
          </div>
          <button
            className="primary"
            onClick={() =>
              view === "projects" ? setProjectEditor("new") : setEditor("new")
            }
          >
            <Icon name="plus" size={18} />
            {view === "projects"
              ? "Новый проект"
              : view === "note"
                ? "Заметка"
                : "Задача"}
          </button>
        </header>
        {selectedProject?.description && view !== "projects" && (
          <p className="project-description">{selectedProject.description}</p>
        )}

        {error && (
          <div className="alert" role="alert">
            {error}
            <button
              className="text-button"
              onClick={() => setRevision((r) => r + 1)}
            >
              Повторить
            </button>
          </div>
        )}
        {notice && (
          <div className="toast" role="status">
            <Icon name="check" size={17} />
            <span>{notice}</span>
            {undo && (
              <button
                disabled={busy}
                onClick={() =>
                  perform(
                    () => mutate(`/records/${undo.id}/restore`, "POST"),
                    "Запись восстановлена",
                  ).then((ok) => {
                    if (ok) setUndo(null);
                  })
                }
              >
                Отменить
              </button>
            )}
            <button
              className="icon-button"
              aria-label="Скрыть сообщение"
              onClick={() => {
                setNotice("");
                setUndo(null);
              }}
            >
              <Icon name="close" size={15} />
            </button>
          </div>
        )}

        {view === "projects" ? (
          <div className="project-grid">
            {projects.map((p) => (
              <article className="project-card" key={p.id}>
                <Icon name="folder" size={26} />
                <h2>{projectPath(projects, p.id)}</h2>
                <p>{p.description || "Описание пока не добавлено"}</p>
                <div>
                  <button
                    className="text-button"
                    onClick={() => {
                      setProject(p.id);
                      setView("task");
                    }}
                  >
                    Открыть задачи
                  </button>
                  <button
                    className="text-button muted"
                    onClick={() => setProjectEditor(p)}
                  >
                    Изменить
                  </button>
                </div>
              </article>
            ))}
            {!projects.length && !loading && (
              <Empty
                title="Собери записи по темам"
                text="Создай проект, когда захочешь объединить связанные задачи и заметки."
                icon="folder"
              />
            )}
          </div>
        ) : (
          <>
            <div className="toolbar">
              <label className="search">
                <Icon name="search" size={19} />
                <input
                  aria-label="Поиск записей"
                  placeholder="Поиск по названию и тексту"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                />
              </label>
              <button
                className="secondary refresh"
                onClick={() => setRevision((r) => r + 1)}
              >
                Обновить
              </button>
            </div>
            <div className="filters">
              <select
                aria-label="Фильтр по проекту"
                value={project}
                onChange={(e) => setProject(e.target.value)}
              >
                <option value="all">Все проекты</option>
                <option value="inbox">Входящие</option>
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {projectPath(projects, p.id)}
                  </option>
                ))}
              </select>
              {view === "task" && (
                <>
                  <select
                    aria-label="Статус задач"
                    value={status}
                    onChange={(e) => setStatus(e.target.value)}
                  >
                    <option value="unfinished">Невыполненные</option>
                    <option value="all">Все статусы</option>
                    {Object.entries(statusNames).map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label="Приоритет задач"
                    value={priority}
                    onChange={(e) => setPriority(e.target.value)}
                  >
                    <option value="">Любой приоритет</option>
                    {Object.entries(priorities).map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                  <label className="date-filter">
                    <Icon name="calendar" size={17} />
                    <input
                      aria-label="Задачи на дату"
                      type="date"
                      value={day}
                      onChange={(e) => setDay(e.target.value)}
                    />
                  </label>
                  <button
                    className={day === today ? "chip selected" : "chip"}
                    onClick={() => setDay(day === today ? "" : today)}
                  >
                    Сегодня
                  </button>
                </>
              )}
              {(project !== "all" ||
                query ||
                priority ||
                day ||
                status !== "unfinished") && (
                <button className="text-button muted" onClick={resetFilters}>
                  Сбросить
                </button>
              )}
            </div>
            <div className="list-caption">
              <span>
                {loading
                  ? "Загрузка…"
                  : records.length
                    ? `Показано ${offset + 1}–${offset + records.length}`
                    : "Нет записей"}
              </span>
              {view === "task" && day && (
                <span>Плановая дата или крайний срок</span>
              )}
            </div>
            <div className="records" aria-busy={loading}>
              {loading && !records.length ? (
                <div className="loading">Загружаем записи…</div>
              ) : (
                records.map((item) => (
                  <article
                    key={item.id}
                    className={
                      "record " + (item.status === "done" ? "completed" : "")
                    }
                  >
                    {item.kind === "task" ? (
                      <button
                        className="checkbox"
                        aria-label={
                          item.status === "done"
                            ? `Вернуть задачу ${item.title}`
                            : `Выполнить задачу ${item.title}`
                        }
                        aria-pressed={item.status === "done"}
                        disabled={busy}
                        onClick={() =>
                          perform(
                            () =>
                              mutate(`/records/${item.id}`, "PATCH", {
                                status:
                                  item.status === "done" ? "todo" : "done",
                                expected_version: item.version,
                              }),
                            item.status === "done"
                              ? "Задача возвращена"
                              : "Задача выполнена",
                          )
                        }
                      >
                        {item.status === "done" && (
                          <Icon name="check" size={15} />
                        )}
                      </button>
                    ) : (
                      <span className="note-icon">
                        <Icon name="note" />
                      </span>
                    )}
                    <div className="record-content">
                      <button
                        className="record-title"
                        onClick={() => setEditor(item)}
                      >
                        {item.title}
                      </button>
                      {item.body && (
                        <p className="record-excerpt">{item.body}</p>
                      )}
                      <div className="record-meta">
                        <span className="project-label">
                          <Icon name="folder" size={13} />
                          {projectName(item.project_id)}
                        </span>
                        {item.priority && (
                          <span className={"priority " + item.priority}>
                            {priorities[item.priority]}
                          </span>
                        )}
                        {item.status === "in_progress" && <span>В работе</span>}
                        {item.planned_date && (
                          <span>План · {formatDate(item.planned_date)}</span>
                        )}
                        {item.deadline && (
                          <span
                            className={
                              item.deadline < today && item.status !== "done"
                                ? "overdue"
                                : ""
                            }
                          >
                            До {formatDate(item.deadline)}
                          </span>
                        )}
                        {item.sources.length > 0 && (
                          <button
                            className="text-button"
                            onClick={() => void openSource(item.sources[0])}
                          >
                            Источники · {item.sources.length}
                          </button>
                        )}
                      </div>
                    </div>
                    <button
                      className="edit-button"
                      onClick={() => setEditor(item)}
                    >
                      Открыть
                    </button>
                  </article>
                ))
              )}
              {!loading && !records.length && (
                <Empty
                  title={
                    query || day || project !== "all"
                      ? "Здесь пока ничего нет"
                      : view === "note"
                        ? "Место для важных мыслей"
                        : "Начни с одной задачи"
                  }
                  text={
                    query || day || project !== "all"
                      ? "Попробуй изменить фильтры или добавить запись."
                      : "Добавь запись здесь или отправь её своему боту в Telegram."
                  }
                  icon={view === "note" ? "note" : "check"}
                />
              )}
            </div>
            {(offset > 0 || more) && (
              <div className="pagination">
                <button
                  className="secondary"
                  disabled={!offset || loading}
                  onClick={() => setOffset(Math.max(0, offset - 50))}
                >
                  Назад
                </button>
                <button
                  className="secondary"
                  disabled={!more || loading}
                  onClick={() => setOffset(offset + 50)}
                >
                  Дальше
                </button>
              </div>
            )}
          </>
        )}
      </main>

      {editor && (
        <RecordEditor
          item={editor === "new" ? null : editor}
          kind={view === "note" ? "note" : "task"}
          projects={projects}
          initialProject={project}
          error={error}
          busy={busy}
          perform={perform}
          close={() => setEditor(null)}
          onDelete={(item) => {
            setUndo(item);
          }}
          showSource={openSource}
        />
      )}
      {projectEditor && (
        <ProjectEditor
          projects={projects}
          project={projectEditor === "new" ? null : projectEditor}
          error={error}
          busy={busy}
          perform={perform}
          close={() => setProjectEditor(null)}
        />
      )}
      {source && (
        <Modal title={source.title} close={() => setSource(null)}>
          <div className="source-content">
            <p className="muted">
              {source.kind === "file"
                ? "Файл"
                : source.kind === "post"
                  ? "Пост"
                  : "Ссылка"}
            </p>
            {source.url && (
              <a
                className="primary external"
                href={source.url}
                target="_blank"
                rel="noopener noreferrer"
              >
                Открыть оригинал <Icon name="arrow" size={16} />
              </a>
            )}
            {source.has_file && (
              <button
                className="secondary"
                onClick={() =>
                  downloadSource(
                    source.id,
                    source.filename || "document",
                  ).catch((e) => setError(e.message))
                }
              >
                Скачать файл
              </button>
            )}
            <pre>
              {source.content || "Содержимое доступно по ссылке на оригинал."}
            </pre>
          </div>
        </Modal>
      )}
    </div>
  );
}

function formatDate(value: string) {
  return new Intl.DateTimeFormat("ru-RU", {
    day: "numeric",
    month: "short",
  }).format(new Date(value + "T12:00:00"));
}
function Empty({
  title,
  text,
  icon,
}: {
  title: string;
  text: string;
  icon: string;
}) {
  return (
    <div className="empty">
      <span>
        <Icon name={icon} size={30} />
      </span>
      <h2>{title}</h2>
      <p>{text}</p>
    </div>
  );
}
type Perform = (
  work: () => Promise<unknown>,
  message: string,
) => Promise<boolean>;

function ProjectEditor({
  projects,
  project,
  error,
  busy,
  perform,
  close,
}: {
  projects: Project[];
  project: Project | null;
  error: string;
  busy: boolean;
  perform: Perform;
  close(): void;
}) {
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const body = {
      name: data.get("name"),
      description: data.get("description"),
      parent_id: data.get("parent_id") || null,
      ...(project ? { expected_version: project.version } : {}),
    };
    if (
      await perform(
        () =>
          mutate(
            project ? `/projects/${project.id}` : "/projects",
            project ? "PATCH" : "POST",
            body,
          ),
        "Проект сохранён",
      )
    )
      close();
  }
  return (
    <Modal title={project ? "Изменить проект" : "Новый проект"} close={close}>
      <form onSubmit={submit}>
        {error && (
          <p className="field-error" role="alert">
            {error}
          </p>
        )}
        <label>
          Название
          <input
            name="name"
            required
            maxLength={160}
            defaultValue={project?.name}
            autoFocus
          />
        </label>
        <label>
          Родительский проект
          <select name="parent_id" defaultValue={project?.parent_id || ""}>
            <option value="">Без родителя</option>
            {projects.filter((p) => p.id !== project?.id).map((p) => (
              <option key={p.id} value={p.id}>{projectPath(projects, p.id)}</option>
            ))}
          </select>
        </label>
        <label>
          Описание
          <textarea
            name="description"
            rows={4}
            maxLength={5000}
            placeholder="О чём этот проект"
            defaultValue={project?.description}
          />
        </label>
        <div className="form-actions">
          <button type="button" className="secondary" onClick={close}>
            Отмена
          </button>
          <button className="primary" disabled={busy}>
            Сохранить
          </button>
        </div>
      </form>
    </Modal>
  );
}

function RecordEditor({
  item,
  kind,
  projects,
  initialProject,
  error,
  busy,
  perform,
  close,
  onDelete,
  showSource,
}: {
  item: Item | null;
  kind: "task" | "note";
  projects: Project[];
  initialProject: string;
  error: string;
  busy: boolean;
  perform: Perform;
  close(): void;
  onDelete(item: Item): void;
  showSource(source: Source): void;
}) {
  kind = item?.kind || kind;
  const [sources, setSources] = useState(item?.sources || []);
  const [link, setLink] = useState("");
  const [linkTitle, setLinkTitle] = useState("");
  const [sourceError, setSourceError] = useState("");
  const [sourceBusy, setSourceBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const body = {
      title: data.get("title"),
      body: data.get("body"),
      project_id: data.get("project_id") || null,
      ...(kind === "task"
        ? {
            priority: data.get("priority"),
            status: data.get("status"),
            planned_date: data.get("planned_date") || null,
            deadline: data.get("deadline") || null,
          }
        : {}),
      ...(item ? {} : { kind }),
    };
    if (
      await perform(
        () =>
          mutate(
            item ? `/records/${item.id}` : "/records",
            item ? "PATCH" : "POST",
            { ...body, ...(item ? { expected_version: item.version } : {}) },
          ),
        "Запись сохранена",
      )
    )
      close();
  }
  async function attach(source: Source) {
    await mutate(`/records/${item!.id}/sources/${source.id}`, "POST");
    setSources((old) => [...old, source]);
    setLink("");
    setLinkTitle("");
  }
  async function addLink() {
    setSourceBusy(true);
    setSourceError("");
    try {
      await attach(
        await api<Source>("/sources/link", {
          method: "POST",
          body: JSON.stringify({ title: linkTitle || link, url: link }),
        }),
      );
    } catch (e) {
      setSourceError(
        e instanceof Error ? e.message : "Не удалось добавить ссылку.",
      );
    } finally {
      setSourceBusy(false);
    }
  }
  async function addFile(file: File) {
    setSourceBusy(true);
    setSourceError("");
    try {
      const data = new FormData();
      data.set("file", file);
      await attach(
        await api<Source>("/sources/file", { method: "POST", body: data }),
      );
    } catch (e) {
      setSourceError(
        e instanceof Error ? e.message : "Не удалось добавить файл.",
      );
    } finally {
      setSourceBusy(false);
    }
  }
  return (
    <Modal
      title={
        item
          ? kind === "task"
            ? "Задача"
            : "Заметка"
          : kind === "task"
            ? "Новая задача"
            : "Новая заметка"
      }
      close={close}
    >
      <form onSubmit={submit}>
        {error && (
          <p className="field-error" role="alert">
            {error}
          </p>
        )}
        <label>
          Название
          <input
            name="title"
            required
            maxLength={500}
            defaultValue={item?.title}
            autoFocus
            placeholder={
              kind === "task" ? "Что нужно сделать?" : "О чём заметка?"
            }
          />
        </label>
        <label>
          {kind === "task" ? "Описание" : "Содержание"}
          <textarea
            name="body"
            rows={5}
            maxLength={100000}
            defaultValue={item?.body}
            placeholder="Добавь подробности"
          />
        </label>
        <label>
          Проект
          <select
            name="project_id"
            defaultValue={
              item?.project_id ||
              (projects.some((p) => p.id === initialProject)
                ? initialProject
                : "")
            }
          >
            <option value="">Без проекта · Входящие</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {projectPath(projects, p.id)}
              </option>
            ))}
          </select>
        </label>
        {kind === "task" && (
          <>
            <div className="form-grid">
              <label>
                Статус
                <select name="status" defaultValue={item?.status || "todo"}>
                  {Object.entries(statusNames).map(([value, label]) => (
                    <option value={value} key={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Приоритет
                <select
                  name="priority"
                  defaultValue={item?.priority || "medium"}
                >
                  {Object.entries(priorities).map(([value, label]) => (
                    <option value={value} key={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="form-grid">
              <label>
                Плановая дата
                <input
                  type="date"
                  name="planned_date"
                  defaultValue={item?.planned_date || ""}
                />
              </label>
              <label>
                Крайний срок
                <input
                  type="date"
                  name="deadline"
                  defaultValue={item?.deadline || ""}
                />
              </label>
            </div>
          </>
        )}
        {item && (
          <section className="sources">
            <h3>Источники</h3>
            {sources.map((source) => (
              <div className="source-row" key={source.id}>
                <button
                  type="button"
                  className="text-button"
                  onClick={() => showSource(source)}
                >
                  {source.title}
                </button>
                <button
                  type="button"
                  className="text-button muted"
                  disabled={sourceBusy}
                  onClick={async () => {
                    if (
                      await perform(
                        () =>
                          mutate(
                            `/records/${item.id}/sources/${source.id}`,
                            "DELETE",
                          ),
                        "Привязка убрана",
                      )
                    )
                      setSources((old) =>
                        old.filter((s) => s.id !== source.id),
                      );
                  }}
                >
                  Убрать
                </button>
              </div>
            ))}
            <div className="source-link">
              <input
                aria-label="Ссылка на источник"
                type="url"
                placeholder="https://…"
                value={link}
                onChange={(e) => setLink(e.target.value)}
              />
              <button
                className="secondary"
                type="button"
                disabled={!link || sourceBusy}
                onClick={addLink}
              >
                Добавить
              </button>
            </div>
            <input
              aria-label="Название ссылки"
              placeholder="Название ссылки (необязательно)"
              value={linkTitle}
              onChange={(e) => setLinkTitle(e.target.value)}
            />
            <label className="upload">
              Прикрепить файл
              <input
                type="file"
                accept=".txt,.md,.markdown,.docx,.pdf"
                disabled={sourceBusy}
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) void addFile(file);
                  e.target.value = "";
                }}
              />
            </label>
            {sourceError && (
              <p className="field-error" role="alert">
                {sourceError}
              </p>
            )}
          </section>
        )}
        <div className="form-actions">
          {item && (
            <button
              type="button"
              className="danger"
              disabled={busy || sourceBusy}
              onClick={async () => {
                if (
                  await perform(
                    () => mutate(`/records/${item.id}`, "DELETE"),
                    "Запись удалена",
                  )
                ) {
                  onDelete(item);
                  close();
                }
              }}
            >
              Удалить
            </button>
          )}
          <button type="button" className="secondary" onClick={close}>
            Отмена
          </button>
          <button className="primary" disabled={busy || sourceBusy}>
            Сохранить
          </button>
        </div>
      </form>
    </Modal>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
