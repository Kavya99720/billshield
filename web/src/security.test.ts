// sec22: no dangerouslySetInnerHTML or web storage in web/src, and no API key /
// X-Actor-Id header anywhere in the app source (SEC-22, SEC-21). This file is itself
// excluded by the ".test.ts" glob below (it legitimately names the forbidden
// strings). Uses Vite's import.meta.glob (raw text, eager) rather than Node's fs/path,
// so no @types/node dependency is needed (NFR-01, POLICY §7).
import { describe, expect, it } from "vitest";

const FORBIDDEN = ["dangerouslySetInnerHTML", "localStorage", "sessionStorage", "X-API-Key", "X-Actor-Id"];

const sourceFiles = import.meta.glob("./**/*.{ts,tsx}", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

describe("sec22: no dangerouslySetInnerHTML or web storage in web/src", () => {
  it("finds none of the forbidden patterns in any non-test source file", () => {
    const files = Object.entries(sourceFiles).filter(([path]) => !/\.(test|spec)\.tsx?$/.test(path));
    expect(files.length).toBeGreaterThan(0);

    const offenders: string[] = [];
    for (const [path, text] of files) {
      for (const pattern of FORBIDDEN) {
        if (text.includes(pattern)) offenders.push(`${path}: ${pattern}`);
      }
    }
    expect(offenders).toEqual([]);
  });
});
