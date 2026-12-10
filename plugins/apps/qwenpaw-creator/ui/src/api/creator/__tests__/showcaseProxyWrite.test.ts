import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { installMockFetch, type MockRoute } from "@/test/mockFetch";
import {
  PLATFORM_SHOWCASE_VIDEOS_PATH,
  submitShowcase,
  type ShowcaseSummary,
} from "../showcase";

/**
 * The proxied write path is reachable only from the fallback branch: when the
 * gateway has no route, the backend answers in the same summary shape as the
 * read. This file pins that the write path applies the same row normalisation
 * as the read, so a successful submission cannot drop the store's history back
 * to raw platform rows.
 */

const DIRECT = PLATFORM_SHOWCASE_VIDEOS_PATH;
const PROXY = "/api/qwenpaw-creator/showcase";

function installPlatformFetch(
  routes: Array<{ match: string; method?: string; response: MockRoute }>,
) {
  return installMockFetch(
    routes.map((route) => ({
      ...route,
      response: {
        headers: { "Content-Type": "application/json" },
        ...route.response,
      },
    })),
  );
}

const proxySummary: ShowcaseSummary = {
  is_experience_officer: true,
  conditions: { normal: { met: false }, high_quality: { met: false } },
  speedup: { unlocked: false },
  submissions: [],
};

const submission = {
  publish_platform: "douyin",
  video_url: "https://www.douyin.com/video/9",
};

beforeEach(() => {
  vi.spyOn(console, "warn").mockImplementation(() => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("showcase proxied write", () => {
  it("normalises the rows the proxied write returns", async () => {
    installPlatformFetch([
      { match: DIRECT, method: "POST", response: { ok: false, status: 404 } },
      {
        match: `${PROXY}/submissions`,
        method: "POST",
        response: {
          json: {
            ...proxySummary,
            submissions: [
              {
                video_url: "https://www.douyin.com/video/7",
                review_status: "pending",
              },
              // No link: the direct path drops such a row, so the proxy must too.
              { remark: "a row without a link" },
            ],
          },
        },
      },
    ]);

    const summary = await submitShowcase(submission);

    expect(summary.submissions).toHaveLength(1);
    expect(summary.submissions[0]).toMatchObject({
      video_url: "https://www.douyin.com/video/7",
      id: "",
      created_at: "",
      review_status: "pending",
    });
  });
});
