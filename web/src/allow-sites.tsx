import { Globe } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api, messageOf, type User } from "./api";
import { useData } from "./data";
import { ErrorText } from "./ui";

/** Under a cell, or with an app, that asked for sites that are not allowed. An admin can allow them right here. */
export function AllowSites({ sites, kind = "notebooks" }: { sites: string[]; kind?: "notebooks" | "apps" }) {
  const { data: user } = useData<User>("/me");
  const [allowed, setAllowed] = useState<string[]>([]);
  const [error, setError] = useState("");
  if (!user) return null;
  const left = sites.filter((site) => !allowed.includes(site));
  return (
    <div className="blocked-sites" role="status">
      {left.length === 0 ? (
        <p>{kind === "apps" ? "Allowed. Try the app again." : "Allowed. Run the cell again."}</p>
      ) : user.role !== "admin" ? (
        <p>
          <b>LakeDojo blocked {left.join(", ")}.</b> Ask an admin to allow it on the page “Packages and web”.
        </p>
      ) : (
        <>
          <p>
            <b>LakeDojo blocked {left.join(", ")}.</b> If you trust it, allow it for everyone’s {kind}. You can change that
            under <Link to="/packages">Packages and web</Link>.
          </p>
          <div className="buttons">
            {left.map((site) => (
              <button
                key={site}
                onClick={() => {
                  setError("");
                  api(`/web-access/sites?kind=${kind}`, "POST", { site }).then(
                    () => setAllowed((before) => [...before, site]),
                    (e) => setError(messageOf(e)),
                  );
                }}
              >
                <Globe size={16} /> Allow {site}
              </button>
            ))}
          </div>
        </>
      )}
      <ErrorText>{error}</ErrorText>
    </div>
  );
}
