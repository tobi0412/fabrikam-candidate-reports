import type { ZodMiniType } from "zod/mini";
import { errorBody, type FileIssue } from "./contract";

type Mutation = {
  method: "POST" | "PATCH" | "DELETE";
  body?: FormData | object;
  key?: string;
};

export class PortalError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly issues: FileIssue[] = []
  ) {
    super(message);
  }
}

export function endpoint(path: string) {
  return "/api/v1" + path;
}

async function send(path: string, mutation?: Mutation, signal?: AbortSignal) {
  const headers = new Headers();
  let body: BodyInit | undefined;
  if (mutation?.body instanceof FormData) {
    body = mutation.body;
  } else if (mutation?.body !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(mutation.body);
  }
  if (mutation?.key) headers.set("Idempotency-Key", mutation.key);
  const res = await fetch(endpoint(path), {
    method: mutation?.method ?? "GET",
    credentials: "same-origin",
    cache: "no-store",
    headers,
    body,
    signal,
  }).catch((error: unknown) => {
    if (signal?.aborted) throw error;
    throw new PortalError(
      0,
      "portal_connection_failed",
      "Your browser could not reach the portal. Check your connection and try again."
    );
  });
  if (!res.ok) {
    if (res.status === 401 && path !== "/session")
      window.dispatchEvent(new Event("fabrikam:expired"));
    const payload: unknown = await res.json().catch(() => null);
    const error = errorBody.safeParse(payload);
    throw error.success
      ? new PortalError(
          res.status,
          error.data.code,
          error.data.message,
          error.data.issues
        )
      : new PortalError(
          res.status,
          "portal_error_response_invalid",
          "The portal returned an unreadable error response."
        );
  }
  return res;
}

export async function read<T>(
  path: string,
  schema: ZodMiniType<T>,
  signal?: AbortSignal
): Promise<T> {
  const response = await send(path, undefined, signal);
  const payload: unknown = await response.json();
  return schema.parse(payload);
}

export async function mutate<T>(
  path: string,
  schema: ZodMiniType<T>,
  mutation: Mutation,
  signal?: AbortSignal
): Promise<T> {
  const response = await send(path, mutation, signal);
  const payload: unknown = await response.json();
  return schema.parse(payload);
}

export async function remove(
  path: string,
  method: "POST" | "DELETE",
  body?: object
) {
  await send(path, { method, body });
}

const wordMediaType =
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document";

function attachmentFilename(header: string) {
  const ascii = /(?:^|;)\s*filename\s*=\s*(?:"([^"]+)"|([^;]+))/i.exec(header);
  const utf8 = /(?:^|;)\s*filename\*\s*=\s*UTF-8'[^']*'([^;]+)/i.exec(header);
  let filename = ascii?.[1] ?? ascii?.[2];
  if (utf8) {
    try {
      filename = decodeURIComponent(utf8[1].trim());
    } catch {
      // Use the fallback filename if the extended parameter is malformed.
    }
  }
  const safe = filename?.split(/[\\/]/).pop()?.trim();
  return safe && /\.docx$/i.test(safe)
    ? safe
    : "Fabrikam_Template_Preview.docx";
}

export async function downloadWordPreview(
  path: string,
  expectedRevision: number
) {
  const response = await send(path, {
    method: "POST",
    body: { expected_revision: expectedRevision },
  });
  if (response.headers.get("content-type")?.split(";")[0] !== wordMediaType) {
    throw new PortalError(
      response.status,
      "invalid_preview",
      "The preview did not return a Word document. Try downloading it again."
    );
  }
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = attachmentFilename(
    response.headers.get("content-disposition") ?? ""
  );
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function fileForm(file: File) {
  const data = new FormData();
  data.append("file", file);
  return data;
}

export function message(error: unknown) {
  return error instanceof PortalError
    ? error.message
    : "The request could not be completed. Try again.";
}
