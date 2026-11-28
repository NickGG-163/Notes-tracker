import type { Result } from "./types";

const telegram = window.Telegram?.WebApp;
const local = ["127.0.0.1", "localhost"].includes(window.location.hostname);
const devToken =
  import.meta.env.DEV && local
    ? new URLSearchParams(window.location.hash.slice(1)).get("dev")
    : null;

export function hasSession() {
  return Boolean(telegram?.initData || devToken);
}

export async function api<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set(
    "Authorization",
    devToken ? `Bearer ${devToken}` : `tma ${telegram?.initData || ""}`,
  );
  if (options.body && !(options.body instanceof FormData))
    headers.set("Content-Type", "application/json");
  if (options.method && options.method !== "GET")
    headers.set("Idempotency-Key", crypto.randomUUID());
  const response = await fetch("/api" + path, { ...options, headers });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const detail =
      typeof error.detail === "string"
        ? error.detail
        : "Проверь заполненные поля и повтори действие.";
    throw new Error(detail);
  }
  return response.json();
}

export function mutate(path: string, method: string, body?: unknown) {
  return api<Result>(path, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export async function downloadSource(id: string, filename: string) {
  const headers = {
    Authorization: devToken
      ? `Bearer ${devToken}`
      : `tma ${telegram?.initData || ""}`,
  };
  const response = await fetch(`/api/sources/${id}/file`, { headers });
  if (!response.ok) throw new Error("Не удалось скачать исходный файл.");
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
