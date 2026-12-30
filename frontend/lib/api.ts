/** Typed calls to this app's own server, which passes them on to the API. */

import type { components } from "./api-types";

export type Schemas = components["schemas"];

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(status: number, code: string, details: Record<string, unknown> = {}) {
    super(code);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

interface Options {
  json?: unknown;
  file?: File;
}

export async function call<T>(
  method: "GET" | "POST" | "PUT",
  path: string,
  { json, file }: Options = {},
): Promise<T> {
  let reply: Response;
  let body: unknown;
  try {
    reply = await fetch(`/api${path}`, {
      method,
      headers: file
        ? {
            "content-type": "application/octet-stream",
            "x-file-name": encodeURIComponent(file.name),
          }
        : json === undefined
          ? {}
          : { "content-type": "application/json" },
      body: file ?? (json === undefined ? undefined : JSON.stringify(json)),
      cache: "no-store",
    });
    body = await reply.json();
  } catch {
    throw new ApiError(0, method === "GET" ? "app_unreachable" : "api_reply_lost");
  }
  if (!reply.ok) {
    const { error, ...details } = (body ?? {}) as Record<string, unknown>;
    const code = typeof error === "string" ? error : "unexpected_reply";
    // Only the public site has sessions that can end.
    if (code === "not_signed_in" || code === "no_session") location.assign("/welcome?problem=session_ended");
    throw new ApiError(reply.status, code, details);
  }
  return body as T;
}

export const get = <T>(path: string) => call<T>("GET", path);
export const post = <T>(path: string, json: unknown) =>
  call<T>("POST", path, { json });
