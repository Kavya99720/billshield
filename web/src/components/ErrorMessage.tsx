import { Navigate } from "react-router-dom";
import { ApiError } from "../api/client";

// Every page passes its query error through here rather than swallowing it.
// 401 -> redirect to /login (the session expired or was never valid).
// 403 -> the server's own detail text, verbatim, as plain text (e.g. the four-eyes
// message) -- never re-worded and never rendered as HTML (SEC-22).
// Anything else -> status + detail, so nothing fails silently.
export function ErrorMessage({ error }: { error: unknown }) {
  if (error instanceof ApiError) {
    if (error.status === 401) return <Navigate to="/login" replace />;
    if (error.status === 403) return <p role="alert">{error.detail}</p>;
    return (
      <p role="alert">
        Request failed (status {error.status}): {error.detail}
      </p>
    );
  }
  const message = error instanceof Error ? error.message : String(error);
  return <p role="alert">Unexpected error: {message}</p>;
}
