import { expect, spyOn, test } from "bun:test";
import worker from "../workers/tableau-scheduler/index.js";

test.each([
  ["2026-01-15", 10],
  ["2026-07-15", 9],
  ["2026-03-08", 9],
  ["2026-11-01", 10],
])("dispatches once at 4 a.m. Central on %s", async (date, dispatchHour) => {
  const midnightUtc = Date.parse(`${date}T00:00:00Z`);
  const early = { scheduledTime: midnightUtc + 9 * 3_600_000 };
  const late = { scheduledTime: midnightUtc + 10 * 3_600_000 };
  const [dispatch, skip] = dispatchHour === 9 ? [early, late] : [late, early];

  await expect(worker.scheduled(dispatch, {})).rejects.toThrow("GITHUB_DISPATCH_TOKEN is missing");
  await expect(worker.scheduled(skip, {})).resolves.toBeUndefined();
});

test("reports the GitHub error without exposing the token", async () => {
  const token = "test-dispatch-token";
  const fetchMock = spyOn(globalThis, "fetch").mockResolvedValue(
    Response.json({ message: `Invalid credential ${token}` }, { status: 403 }),
  );

  try {
    await expect(worker.scheduled(
      { scheduledTime: Date.parse("2026-01-15T10:00:00Z") },
      { GITHUB_DISPATCH_TOKEN: token },
    )).rejects.toThrow("GitHub workflow dispatch failed (HTTP 403): Invalid credential [redacted]");
  } finally {
    fetchMock.mockRestore();
  }
});
