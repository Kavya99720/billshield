import type { ReactNode } from "react";
import { Link, NavLink } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";

export function Layout({ children }: { children: ReactNode }) {
  const { me, logout } = useAuth();

  return (
    <div className="app-shell">
      <header className="sidebar">
        <Link className="brand" to="/cases">
          BillShield
        </Link>
        <nav className="nav">
          <NavLink to="/cases">Cases</NavLink>
          <NavLink to="/upload">Upload</NavLink>
        </nav>
        {me && (
          <div className="sidebar-user">
            <p>
              Signed in as <strong>{me.display_name}</strong> ({me.role})
            </p>
            <button type="button" className="btn btn-secondary" onClick={() => void logout()}>
              Log out
            </button>
          </div>
        )}
      </header>
      <main className="content">{children}</main>
    </div>
  );
}
