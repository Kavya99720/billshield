import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";

export function Layout({ children }: { children: ReactNode }) {
  const { me, logout } = useAuth();

  return (
    <div>
      <header>
        <Link to="/cases">BillShield</Link>
        {" "}
        <Link to="/cases">Cases</Link>
        {" "}
        <Link to="/upload">Upload</Link>
        {me && (
          <span>
            {" "}
            — Signed in as <strong>{me.display_name}</strong> ({me.role}){" "}
            <button type="button" onClick={() => void logout()}>
              Log out
            </button>
          </span>
        )}
      </header>
      <main>{children}</main>
    </div>
  );
}
