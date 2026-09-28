import "@testing-library/jest-dom/vitest";
import { afterAll, afterEach, beforeAll } from "vitest";
import { cleanup } from "@testing-library/react";
import { server } from "./server";
import {
  resetCapturedAnalyses,
  resetCapturedCorrections,
  resetCapturedLetterGenerate,
  resetCapturedReviews,
  resetCapturedUploads,
  resetMutableCaseDetail,
} from "./handlers";

// onUnhandledRequest: "error" -- no test may reach a real network; every request
// must be mocked (NFR-02's fake-only rule, applied to this frontend suite too).
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  resetMutableCaseDetail();
  resetCapturedReviews();
  resetCapturedLetterGenerate();
  resetCapturedUploads();
  resetCapturedAnalyses();
  resetCapturedCorrections();
});
afterAll(() => server.close());

// RTL's own auto-cleanup only registers itself against a global `afterEach`, which
// we don't have (test.globals is off, by design -- see tsconfig.app.json). Unmount
// explicitly instead, so each test starts from a clean DOM.
afterEach(() => cleanup());
