export type Role = "admin" | "editor" | "viewer";

export type User = {
  id: number;
  email: string;
  name: string;
  /** What the person is in the workspace where they work now. Admin only for an admin of LakeDojo. */
  role: Role;
  active: boolean;
  created_at: string;
  last_login_at: string | null;
  admin: boolean;
  /** Whether they choose the members of this workspace. */
  manages: boolean;
  workspace: number | null;
  workspace_name: string | null;
  workspaces: { id: number; name: string }[];
};

// Each tab works in one workspace, so two tabs can show two of them.
const WORKSPACE = "lakedojo-workspace";
const HEADER = "X-LakeDojo-Workspace";

/** A link from an email or from someone else says where it belongs. */
function fromLink() {
  const address = new URL(location.href);
  const wanted = address.searchParams.get("workspace");
  if (!wanted) return;
  if (/^\d+$/.test(wanted)) sessionStorage.setItem(WORKSPACE, wanted);
  address.searchParams.delete("workspace");
  history.replaceState(history.state, "", address);
}
fromLink();

export function workspaceNow(): number | null {
  return Number(sessionStorage.getItem(WORKSPACE)) || null;
}

/** After this, everything that the tab asks is about that workspace. */
export function workInWorkspace(workspace: number | null) {
  if (workspace) sessionStorage.setItem(WORKSPACE, String(workspace));
  else sessionStorage.removeItem(WORKSPACE);
}

/** Opens another workspace in this tab. The pages start again, because nothing of the old one fits. */
export async function switchWorkspace(workspace: number, path = "/") {
  workInWorkspace(workspace);
  await api(`/me/workspace/${workspace}`, "POST").catch(() => {});
  location.assign(path);
}

export function inWorkspace(headers: Record<string, string> = {}): Record<string, string> {
  const workspace = workspaceNow();
  return workspace ? { ...headers, [HEADER]: String(workspace) } : headers;
}

/** For a plain link to a file, which can't say more than its address. */
export function linkHere(path: string): string {
  const workspace = workspaceNow();
  return workspace ? `${path}${path.includes("?") ? "&" : "?"}workspace=${workspace}` : path;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

/** Called when the server says the session has ended, to return to the sign-in page. */
let onSignedOut = () => {};
export function whenSignedOut(callback: () => void) {
  onSignedOut = callback;
}

export async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  let reply: Response;
  try {
    reply = await fetch(`/api${path}`, {
      method,
      headers: inWorkspace(body === undefined || body instanceof File ? {} : { "Content-Type": "application/json" }),
      body: body === undefined || body instanceof File ? body : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Can't reach the LakeDojo server. Check that it is running.");
  }
  if (reply.status === 204) return undefined as T;
  if (reply.ok && !reply.headers.get("content-type")?.includes("json")) return (await reply.blob()) as T;
  const data = await reply.json().catch(() => null);
  if (reply.ok) return data as T;
  if (reply.status === 401 && path !== "/login") onSignedOut();
  const detail = data?.detail;
  const message =
    typeof detail === "string"
      ? detail
      : reply.status === 422
        ? "Some fields are not valid. Check them and try again."
        : "Something went wrong on the server. Try again.";
  throw new ApiError(reply.status, message);
}

export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "Something went wrong.";
}
