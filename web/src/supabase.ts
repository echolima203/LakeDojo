type Settings = { host?: string; port?: number; database: string; username?: string; encryption?: string };

const CLOUD = /\.supabase\.(com|co)$/i;
/** The names in a connection string for what LakeDojo calls encryption. */
const MODES: Record<string, string> = { disable: "none", require: "required", "verify-ca": "verified", "verify-full": "verified" };
const WANTED = "Paste the whole connection string from Supabase. It starts with postgresql:// and has your project in it.";

/** What the string from the Connect button in Supabase says. A password in it is not used. */
export function readConnectionString(text: string) {
  // Not with URL, because people leave [YOUR-PASSWORD] in it, or a password with an @ or a /.
  const parts = /^\s*["']?postgres(?:ql)?:\/\/([^:@/\s]+)(?::.*)?@([^@:/?\s]+)(?::(\d{1,5}))?\/([^/?\s"']+)(?:\?([^\s"']*))?["']?\s*$/i.exec(text);
  if (!parts) throw new Error(WANTED);
  const [, username, host, port, database, more] = parts;
  const mode = MODES[new URLSearchParams(more).get("sslmode") ?? ""];
  try {
    return {
      host: host.toLowerCase(),
      port: Number(port ?? 5432),
      database: decodeURIComponent(database),
      username: decodeURIComponent(username),
      encryption: CLOUD.test(host) ? "verified" : (mode ?? "required"),
    };
  } catch {
    throw new Error(WANTED);
  }
}

/** The same string, without a password. */
export function connectionString({ host = "", port, database, username = "", encryption }: Settings) {
  const mode = CLOUD.test(host) || encryption === "required" ? "" : `?sslmode=${encryption === "none" ? "disable" : "verify-full"}`;
  return `postgresql://${encodeURIComponent(username)}@${host}:${port}/${encodeURIComponent(database)}${mode}`;
}
