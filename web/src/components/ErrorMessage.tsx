import { Navigate } from "react-router-dom";
import { ApiError } from "../api/client";

// Every page passes its query error through here rather than swallowing it.
// 401 -> redirect to /login (the session expired or was never valid).
// 403 -> the server's own detail text, verbatim, as plain text (e.g. the four-eyes
// message) -- never re-worded and never rendered as HTML (SEC-22).
// 400 -> detail, plus the offending field paths when the server's RequestValidationError
// handler included them (FR-38).
// Anything else -> status + detail, so nothing fails silently.
export function ErrorMessage({ error }: { error: unknown }) {
  if (error instanceof ApiError) {
    if (error.status === 401) return <Navigate to="/login" replace />;
    if (error.status === 403) return <p role="alert" className="alert">{error.detail}</p>;
    if (error.status === 400 && error.fields && error.fields.length > 0) {
      return (
        <p role="alert" className="alert">
          {error.detail} (fields: {error.fields.join(", ")})
        </p>
      );
    }
    return (
      <p role="alert" className="alert">
        Request failed (status {error.status}): {error.detail}
      </p>
    );
  }
  const message = error instanceof Error ? error.message : String(error);
  return (
    <p role="alert" className="alert">
      Unexpected error: {message}
    </p>
  );
}
