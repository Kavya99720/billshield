import "@testing-library/jest-dom/vitest";
import { afterAll, afterEach, beforeAll } from "vitest";
import { cleanup, configure } from "@testing-library/react";
import { notifyManager } from "@tanstack/react-query";
import { server } from "./server";

// Testing Library's default 1000ms findBy*/waitFor timeout is tight on a cold run (the
// first Vitest invocation in a process, before transforms are cached) -- long enough
// for a full login -> upload -> analyse round trip through several React Query
// refetches to occasionally miss it and flake, even though the same assertion is
// comfortably met on a warm run. 5000ms matches Vitest's own default per-test timeout.
configure({ asyncUtilTimeout: 5000 });

// Make TanStack Query deliver cache notifications in a microtask instead of its default
// setTimeout(0). LoginPage calls navigate() right after AuthProvider.login() has done
// setQueryData(["me"], ...). With the default macrotask scheduling, React can render the
// navigation before AuthProvider has re-rendered with the new session, so RequireAuth
// still sees "signed out" and bounces back to /login -- and nothing ever moves the page
// on from there. Which one runs first depends on the platform's timer/scheduler
// ordering, which is why this showed up on the Linux CI runner but not on Windows. A
// microtask always runs before React's next scheduled render, so the order is fixed.
notifyManager.setScheduler((callback) => queueMicrotask(callback));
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
