import {
  Activity,
  Bell,
  CircleDollarSign,
  DatabaseBackup,
  House,
  KeyRound,
  Layers,
  LogIn,
  LogOut,
  Mail,
  Menu,
  Package,
  ScrollText,
  SquareCode,
  Users,
} from "lucide-react";
import { Component, lazy, type ReactNode, Suspense, useEffect, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router";
import { api, messageOf, switchWorkspace, type User } from "./api";
import { areas } from "./areas";
import { PASSWORD_HINT } from "./auth";
import { BesideContext, useBesideState, WIDE } from "./beside";
import { useNew } from "./notify";
import { SearchButton } from "./search";
import { Dialog, Field, Form, Logo, ShifuFace } from "./ui";

// The page of Shifu itself is the whole chat, and these editors put Shifu beside them on their own.
const PageShifu = lazy(() => import("./shifu").then((page) => ({ default: page.PageShifu })));
const ON_SHIFU = /^\/shifu(\/|$)/;
const WITH_THEIR_OWN = /^\/(sql(\/|$)|notebooks\/.|apps\/\d+\/edit)/;

/** When a page breaks, the menu stays, and going to another page starts fresh. */
class Safely extends Component<{ path: string; children: ReactNode }, { broken: boolean }> {
  state = { broken: false };
  static getDerivedStateFromError() {
    return { broken: true };
  }
  componentDidUpdate(before: { path: string }) {
    if (this.state.broken && before.path !== this.props.path) this.setState({ broken: false });
  }
  render() {
    if (!this.state.broken) return this.props.children;
    return (
      <>
        <h1>This page stopped working</h1>
        <p>Sorry, that is a mistake in LakeDojo. What you saved is still there.</p>
        <p className="note">
          <button onClick={() => location.reload()}>Load the page again</button>
        </p>
      </>
    );
  }
}

export function Shell({ user, onSignedOut }: { user: User; onSignedOut: () => void }) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [changingPassword, setChangingPassword] = useState(false);
  const [error, setError] = useState("");
  const { pathname, state } = useLocation();
  const beside = useBesideState(user);
  const news = useNew(pathname);
  useEffect(() => {
    setMenuOpen(false);
    // On a small screen Shifu covers the page that someone goes to.
    if (!matchMedia(WIDE).matches && !(state as { shifu?: boolean } | null)?.shifu) beside.show(false);
  }, [pathname]);

  return (
    <BesideContext value={beside}>
      <div className="shell">
        <header>
          <button
            className="icon menu-button"
            aria-label="Menu"
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen(!menuOpen)}
          >
            <Menu size={20} />
            {news > 0 && <i className="news" aria-hidden="true" />}
          </button>
          <Link to="/" className="plain">
            <Logo />
          </Link>
          <SearchButton />
          <div className="account">
            {!ON_SHIFU.test(pathname) && (
              <button className="shifu-button" aria-pressed={beside.open} onClick={() => beside.show(!beside.open)}>
                <ShifuFace />{" "}
                <span>
                  {!beside.waiting ? "Ask Shifu" : beside.waiting.ready ? "Shifu has answered" : "Shifu is working"}
                </span>
                {beside.waiting && <i className={beside.waiting.ready ? "sign ready" : "sign"} aria-hidden="true" />}
              </button>
            )}
            <span className="account-name">
              {user.name} <span className="tag">{user.role}</span>
            </span>
            <Link to="/tokens" className="button icon" title="API tokens" aria-label="API tokens">
              <SquareCode size={18} />
            </Link>
            <button className="icon" title="Change password" aria-label="Change password" onClick={() => setChangingPassword(true)}>
              <KeyRound size={18} />
            </button>
            <button
              className="icon"
              title="Sign out"
              aria-label="Sign out"
              onClick={() => api("/logout", "POST").then(onSignedOut, (e) => setError(messageOf(e)))}
            >
              <LogOut size={18} />
            </button>
          </div>
        </header>
        <nav className={menuOpen ? "open" : ""} aria-label="Main">
          <label className="workspace-switch">
            <span>Workspace</span>
            <select
              value={user.workspace ?? ""}
              disabled={user.workspaces.length < 2}
              onChange={(e) => switchWorkspace(Number(e.target.value))}
            >
              {user.workspaces.map((workspace) => (
                <option key={workspace.id} value={workspace.id}>
                  {workspace.name}
                </option>
              ))}
            </select>
          </label>
          <NavLink to="/" end>
            <House size={18} /> Home
          </NavLink>
          <NavLink to="/notices">
            <Bell size={18} /> Notifications {news > 0 && <span className="count">{news > 99 ? "99+" : news}</span>}
          </NavLink>
          {areas.map(({ path, name, icon: Icon }) => (
            <NavLink
              key={path}
              to={path}
              className={({ isActive }) =>
                isActive || (path === "/catalog" && pathname.startsWith("/connected/")) ? "active" : ""
              }
            >
              <Icon size={18} /> {name}
            </NavLink>
          ))}
          {user.manages && !user.admin && (
            <>
              <h2>Admin of this workspace</h2>
              <NavLink to={`/workspaces/${user.workspace}`}>
                <Users size={18} /> Members
              </NavLink>
            </>
          )}
          {user.role === "admin" && (
            <>
              <h2>Admin</h2>
              <NavLink to="/users">
                <Users size={18} /> Users
              </NavLink>
              <NavLink to="/sso">
                <LogIn size={18} /> Single sign-on
              </NavLink>
              <NavLink to="/workspaces">
                <Layers size={18} /> Workspaces
              </NavLink>
              <NavLink to="/status">
                <Activity size={18} /> Status
              </NavLink>
              <NavLink to="/query-log">
                <ScrollText size={18} /> Query log
              </NavLink>
              <NavLink to="/costs">
                <CircleDollarSign size={18} /> Costs
              </NavLink>
              <NavLink to="/packages">
                <Package size={18} /> Packages and web
              </NavLink>
              <NavLink to="/notifications">
                <Mail size={18} /> Email and channels
              </NavLink>
              <NavLink to="/backups">
                <DatabaseBackup size={18} /> Backups
              </NavLink>
            </>
          )}
        </nav>
        <main>
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          <Safely path={pathname}>
            <Suspense>
              <Outlet />
            </Suspense>
          </Safely>
          {beside.open && !ON_SHIFU.test(pathname) && !WITH_THEIR_OWN.test(pathname) && (
            <Suspense>
              <PageShifu path={pathname} onClose={() => beside.show(false)} />
            </Suspense>
          )}
        </main>
        {changingPassword && (
          <Dialog title="Change password" onClose={() => setChangingPassword(false)}>
            <Form
              submit="Change password"
              onCancel={() => setChangingPassword(false)}
              action={async (values) => {
                await api("/me/password", "POST", values);
                setChangingPassword(false);
              }}
            >
              <p className="muted">This signs you out in your other browsers. Your API tokens keep working.</p>
              <Field label="Current password" name="current" type="password" autoComplete="current-password" required />
              <Field
                label="New password"
                name="new"
                type="password"
                autoComplete="new-password"
                hint={PASSWORD_HINT}
                minLength={10}
                required
              />
            </Form>
          </Dialog>
        )}
      </div>
    </BesideContext>
  );
}
