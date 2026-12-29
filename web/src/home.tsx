import { BookOpen, ChartColumn, Database, SquareTerminal, Users } from "lucide-react";
import { Link } from "react-router";
import type { User } from "./api";
import { type Item, itemLink, useData } from "./data";
import { ItemIcon } from "./item-icon";
import { byRecent } from "./workspace";
import { ShifuFace } from "./ui";

export function Home({ user }: { user: User }) {
  const { data: items } = useData<Item[]>("/items");
  const recent = byRecent(items ?? []).slice(0, 5);
  return (
    <>
      <h1>Welcome, {user.name}</h1>
      <div className="tiles">
        <Link to="/catalog" className="card tile">
          <Database size={22} />
          <div>
            <h2>{user.role === "viewer" ? "Browse data" : "Add data"}</h2>
            <p>
              {user.role === "viewer"
                ? "See the tables and files people shared with you."
                : "Upload a CSV or Excel file as a table, or browse what is there."}
            </p>
          </div>
        </Link>
        <Link to="/sql" className="card tile">
          <SquareTerminal size={22} />
          <div>
            <h2>Write a query</h2>
            <p>Explore your tables with SQL, then save and share it.</p>
          </div>
        </Link>
        <Link to="/notebooks" className="card tile">
          <BookOpen size={22} />
          <div>
            <h2>Open a notebook</h2>
            <p>Mix SQL, Python, Rust and text on one page.</p>
          </div>
        </Link>
        <Link to="/dashboards" className="card tile">
          <ChartColumn size={22} />
          <div>
            <h2>See the numbers</h2>
            <p>Put counters, charts and tables on a dashboard to share.</p>
          </div>
        </Link>
        <Link to="/shifu" className="card tile">
          <ShifuFace size={26} />
          <div>
            <h2>Ask Shifu</h2>
            <p>Get answers about your tables in plain language.</p>
          </div>
        </Link>
        {user.role === "admin" && (
          <Link to="/users" className="card tile">
            <Users size={22} />
            <div>
              <h2>Add people</h2>
              <p>Create accounts and choose what each person can do.</p>
            </div>
          </Link>
        )}
      </div>
      {recent.length > 0 && (
        <>
          <h2 className="section">Recent</h2>
          <ul className="card list">
            {recent.map((item) => (
              <li key={item.id}>
                <ItemIcon kind={item.kind} />
                <Link to={itemLink(item)}>{item.name}</Link>
                {item.access !== "manage" && <span className="muted">By {item.owner}</span>}
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}
