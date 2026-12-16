import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { installMockFetch, type MockRoute } from "@/test/mockFetch";
import {
  checkVideoUrl,
  computeShowcaseConditions,
  DUPLICATE_VIDEO_URL,
  fetchShowcaseSummary,
  fetchSubmittedVideoUrls,
  normalizeVideoUrl,
  PLATFORM_SHOWCASE_VIDEOS_PATH,
  submitShowcase,
  summarizeShowcaseItems,
  type ShowcaseSubmissionRecord,
  type ShowcaseSummary,
} from "../showcase";

/**
 * The showcase has two transports: the browser talks to the platform directly
 * with the subdomain's `console_token` cookie, and falls back to the Creator
 * backend's proxy where a host owns the Platform login instead. These tests pin
 * both the arithmetic the direct path had to take over from the backend, and
 * the fallback boundary - a business rejection must never be replayed against
 * the other transport, because a replayed POST burns a rate-limit slot.
 */

const DIRECT = PLATFORM_SHOWCASE_VIDEOS_PATH;
const PROXY = "/api/qwenpaw-creator/showcase";

/** Platform timestamps are ISO-8601 local time with no offset. */
function daysAgoIso(days: number): string {
  const date = new Date(Date.now() - days * 86_400_000);
  const pad = (value: number) => String(value).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(
      date.getSeconds(),
    )}`
  );
}

/** A row exactly as the platform returns one, before normalisation. */
function row(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: "id-1",
    user_id: "u-1",
    user_name: "张三",
    publish_platform: "douyin",
    publish_platform_label: "抖音",
    video_url: "https://www.douyin.com/video/1",
    review_status: "passed",
    review_status_label: "通过",
    like_count: 0,
    is_high_quality: false,
    publish_at: daysAgoIso(1),
    created_at: daysAgoIso(1),
    ...overrides,
  };
}

/** A normalised record, for exercising the arithmetic directly. */
function item(
  overrides: Partial<ShowcaseSubmissionRecord> = {},
): ShowcaseSubmissionRecord {
  return {
    id: "id-1",
    publish_platform: "douyin",
    video_url: "https://www.douyin.com/video/1",
    review_status: "passed",
    like_count: 0,
    is_high_quality: false,
    publish_at: daysAgoIso(1),
    created_at: daysAgoIso(1),
    ...overrides,
  };
}

function page(items: unknown[], total: number, pageNum = 1) {
  return {
    request_id: "req-1",
    data: { items, total, page: pageNum, page_size: 100 },
    meta: {},
  };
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

/**
 * Install routes whose responses carry the platform's JSON content type, which
 * `platformJson` requires. The gateway-answer tests at the bottom opt out on
 * purpose: a missing content type is exactly what they assert on.
 */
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

let warn: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  warn = vi.spyOn(console, "warn").mockImplementation(() => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("reads the showcase straight from the platform when the gateway routes it", async () => {
  const { calls } = installPlatformFetch([
    {
      match: DIRECT,
      response: {
        json: page([row(), row({ id: "id-2", video_url: "https://x/2" })], 2),
      },
    },
    { match: PROXY, response: { json: proxySummary } },
  ]);

  const summary = await fetchShowcaseSummary();

  expect(calls.map((call) => call.url)).toEqual([
    `${DIRECT}?page=1&pageSize=100`,
  ]);
  expect(summary.submissions.map((entry) => entry.id)).toEqual([
    "id-1",
    "id-2",
  ]);
  // Approved videos inside the window: the standard tier is met.
  expect(summary.conditions.normal.met).toBe(true);
  expect(summary.speedup.unlocked).toBe(false);
});

it("sends the gateway cookie and asks for JSON", async () => {
  const { calls } = installPlatformFetch([
    { match: DIRECT, response: { json: page([], 0) } },
  ]);

  await fetchShowcaseSummary();

  expect(calls[0].headers.accept).toBe("application/json");
});

it("drops a row without a link instead of blanking the whole list", async () => {
  installPlatformFetch([
    { match: DIRECT, response: { json: page([row(), { id: "broken" }], 2) } },
  ]);

  const summary = await fetchShowcaseSummary();

  expect(summary.submissions).toHaveLength(1);
});

it("stops on a short page even when total claims there is more", async () => {
  const full = Array.from({ length: 100 }, (_, index) =>
    row({ id: `a-${index}`, video_url: `https://x/${index}` }),
  );
  const { calls } = installPlatformFetch([
    { match: "page=1&", response: { json: page(full, 999) } },
    { match: "page=2&", response: { json: page([row({ id: "b-0" })], 999) } },
    { match: "page=3&", response: { json: page([], 999) } },
  ]);

  const summary = await fetchShowcaseSummary();

  expect(summary.submissions).toHaveLength(101);
  expect(calls.map((call) => call.url)).toEqual([
    `${DIRECT}?page=1&pageSize=100`,
    `${DIRECT}?page=2&pageSize=100`,
  ]);
});

it("trusts total once a full page proves it, and reports a runaway history", async () => {
  const full = Array.from({ length: 100 }, (_, index) =>
    row({ id: `a-${index}`, video_url: `https://x/${index}` }),
  );
  const routes = Array.from({ length: 10 }, (_, index) => ({
    match: `page=${index + 1}&`,
    response: { json: page(full, 100_000) },
  }));
  const { calls } = installPlatformFetch(routes);

  const summary = await fetchShowcaseSummary();

  expect(calls).toHaveLength(10);
  expect(summary.submissions).toHaveLength(1000);
  expect(warn).toHaveBeenCalledWith(expect.stringContaining("truncated"));
});

it("falls back to the proxy when the gateway has no route for the path", async () => {
  const { calls } = installPlatformFetch([
    { match: DIRECT, response: { ok: false, status: 404, json: {} } },
    { match: PROXY, response: { json: proxySummary } },
  ]);

  await expect(fetchShowcaseSummary()).resolves.toEqual(proxySummary);
  expect(calls.map((call) => call.url)).toEqual([
    `${DIRECT}?page=1&pageSize=100`,
    "/api/qwenpaw-creator/showcase/summary",
  ]);
  expect(warn).toHaveBeenCalledWith(
    expect.stringContaining("falling back to the backend proxy"),
    expect.anything(),
  );
});

it("falls back to the proxy when the gateway refuses the cookie", async () => {
  installPlatformFetch([
    { match: DIRECT, response: { ok: false, status: 401, json: {} } },
    { match: PROXY, response: { json: proxySummary } },
  ]);

  await expect(fetchShowcaseSummary()).resolves.toEqual(proxySummary);
});

it("normalises the rows the backend forwards untouched", async () => {
  installPlatformFetch([
    { match: DIRECT, response: { ok: false, status: 404, json: {} } },
    {
      match: PROXY,
      response: {
        json: {
          ...proxySummary,
          submissions: [
            {
              video_url: "https://www.douyin.com/video/7",
              review_status: "passed",
            },
            // No link: the direct path drops such a row, so the proxy must too.
            { remark: "a row without a link" },
          ],
        },
      },
    },
  ]);

  const summary = await fetchShowcaseSummary();

  expect(summary.submissions).toHaveLength(1);
  expect(summary.submissions[0]).toMatchObject({
    video_url: "https://www.douyin.com/video/7",
    id: "",
    created_at: "",
    review_status: "passed",
  });
});

it("surfaces a platform business failure instead of replaying it", async () => {
  const { calls } = installPlatformFetch([
    {
      match: DIRECT,
      response: {
        ok: false,
        status: 429,
        json: {
          request_id: "req-1",
          error: {
            code: "ASP.COMM.RATE_LIMITED",
            message: "提交过于频繁，请稍后再试",
            retryable: true,
            type: "BUSINESS",
          },
        },
      },
    },
    { match: PROXY, response: { json: proxySummary } },
  ]);

  await expect(fetchShowcaseSummary()).rejects.toMatchObject({
    status: 429,
    code: "ASP.COMM.RATE_LIMITED",
  });
  expect(calls.filter((call) => call.url.includes(PROXY))).toEqual([]);
});

it("counts only approved videos, and only inside each window", () => {
  const conditions = computeShowcaseConditions([
    item({ publish_at: daysAgoIso(1) }),
    item({ id: "id-2", publish_at: daysAgoIso(13) }),
    item({ id: "id-3", publish_at: daysAgoIso(20) }),
    item({ id: "id-4", review_status: "pending", publish_at: daysAgoIso(1) }),
    item({ id: "id-5", publish_at: null }),
  ]);

  // Approved inside 14 days clears the tier; the third is too old.
  expect(conditions.normal.met).toBe(true);
  expect(conditions.high_quality.met).toBe(false);
});

it("meets the standard tier with a single approved video inside 14 days", () => {
  const conditions = computeShowcaseConditions([
    item({ publish_at: daysAgoIso(2) }),
    item({ id: "id-2", publish_at: daysAgoIso(20) }),
  ]);

  expect(conditions.normal.met).toBe(true);
});

it("leaves the standard tier unmet without an approved video in the window", () => {
  const conditions = computeShowcaseConditions([
    item({ publish_at: daysAgoIso(20) }),
    item({ id: "id-2", review_status: "pending", publish_at: daysAgoIso(1) }),
    item({ id: "id-3", publish_at: null }),
  ]);

  expect(conditions.normal.met).toBe(false);
});

it("unlocks the speed-up only for a liked, approved video inside 30 days", () => {
  const summary = summarizeShowcaseItems([
    item({
      is_high_quality: true,
      like_count: 128,
      publish_at: daysAgoIso(20),
    }),
  ]);

  expect(summary.conditions.high_quality.met).toBe(true);
  expect(summary.speedup.unlocked).toBe(true);
  expect(summary.conditions.normal.met).toBe(false);
});

it("ignores a high-quality video older than 30 days", () => {
  const summary = summarizeShowcaseItems([
    item({
      is_high_quality: true,
      like_count: 900,
      publish_at: daysAgoIso(31),
    }),
  ]);

  expect(summary.conditions.high_quality.met).toBe(false);
  expect(summary.speedup.unlocked).toBe(false);
});

it("ignores a liked video the review has not passed", () => {
  const summary = summarizeShowcaseItems([
    item({
      review_status: "pending",
      is_high_quality: true,
      like_count: 128,
      publish_at: daysAgoIso(2),
    }),
  ]);

  expect(summary.conditions.high_quality.met).toBe(false);
});

it("submits straight to the platform, then re-reads the list", async () => {
  const created = row({
    id: "new-1",
    video_url: submission.video_url,
    review_status: "pending",
    publish_at: null,
  });
  const { calls } = installPlatformFetch([
    { match: DIRECT, method: "POST", response: { json: { data: created } } },
    { match: DIRECT, method: "GET", response: { json: page([created], 1) } },
  ]);

  const summary = await submitShowcase({
    publish_platform: " douyin ",
    video_url: ` ${submission.video_url} `,
    remark: " 第一条推广视频 ",
  });

  expect(calls).toHaveLength(2);
  expect(calls[0].method).toBe("POST");
  expect(calls[0].headers["content-type"]).toBe("application/json");
  // Trimmed, and no account id: the platform resolves the submitter itself.
  expect(calls[0].body).toEqual({
    publish_platform: "douyin",
    video_url: submission.video_url,
    remark: "第一条推广视频",
  });
  expect(summary.submissions.map((entry) => entry.id)).toEqual(["new-1"]);
});

it("keeps the platform's duplicate code and never replays the write", async () => {
  const { calls } = installPlatformFetch([
    {
      match: DIRECT,
      method: "POST",
      response: {
        ok: false,
        status: 409,
        json: {
          error: {
            code: DUPLICATE_VIDEO_URL,
            message: "该视频链接已提交过，请勿重复提交",
          },
        },
      },
    },
    { match: PROXY, response: { json: proxySummary } },
  ]);

  await expect(submitShowcase(submission)).rejects.toMatchObject({
    status: 409,
    code: DUPLICATE_VIDEO_URL,
  });
  expect(calls.filter((call) => call.url.includes(PROXY))).toEqual([]);
});

it("does not replay an accepted write when only the re-read fails", async () => {
  const created = row({
    id: "new-1",
    video_url: submission.video_url,
    review_status: "pending",
    publish_at: null,
  });
  const { calls } = installPlatformFetch([
    { match: DIRECT, method: "POST", response: { json: { data: created } } },
    { match: DIRECT, method: "GET", response: { ok: false, status: 500 } },
  ]);

  const summary = await submitShowcase(submission);

  // One POST only: the submission landed, so a retry would double-submit and
  // cost another slot against the 5-per-day limit.
  expect(calls.filter((call) => call.method === "POST")).toHaveLength(1);
  expect(summary.submissions.map((entry) => entry.id)).toEqual(["new-1"]);
});

it("falls back to the proxy for the write when the gateway has no route", async () => {
  const { calls } = installPlatformFetch([
    { match: DIRECT, method: "POST", response: { ok: false, status: 404 } },
    {
      match: `${PROXY}/submissions`,
      method: "POST",
      response: { json: proxySummary },
    },
  ]);

  await expect(submitShowcase(submission)).resolves.toEqual(proxySummary);
  expect(calls.map((call) => call.method)).toEqual(["POST", "POST"]);
  expect(calls[1].url).toBe("/api/qwenpaw-creator/showcase/submissions");
});

it("rejects a non-http link before spending a rate-limit slot", async () => {
  const { calls } = installMockFetch([]);

  await expect(
    submitShowcase({ ...submission, video_url: "ftp://x/1" }),
  ).rejects.toMatchObject({ code: "PLATFORM_SUBMISSION_REJECTED" });
  expect(calls).toEqual([]);
});

it("rejects an unsupported platform code", async () => {
  const { calls } = installMockFetch([]);

  await expect(
    submitShowcase({ ...submission, publish_platform: "myspace" }),
  ).rejects.toMatchObject({ code: "PLATFORM_SUBMISSION_REJECTED" });
  expect(calls).toEqual([]);
});

it("reads the duplicate pre-check list from the platform", async () => {
  installPlatformFetch([
    {
      match: DIRECT,
      response: {
        json: page([row(), row({ id: "id-2", video_url: "https://x/2" })], 2),
      },
    },
  ]);

  await expect(fetchSubmittedVideoUrls()).resolves.toEqual([
    "https://www.douyin.com/video/1",
    "https://x/2",
  ]);
});

it("falls back to the proxy for the duplicate pre-check", async () => {
  installPlatformFetch([
    { match: DIRECT, response: { ok: false, status: 403 } },
    { match: PROXY, response: { json: ["https://x/1"] } },
  ]);

  await expect(fetchSubmittedVideoUrls()).resolves.toEqual(["https://x/1"]);
});

describe("gateway answers that are not the platform API", () => {
  it("refuses a 200 HTML answer instead of reading it as an empty history", async () => {
    const { calls } = installMockFetch([
      // No content type: what an SPA catch-all or an unrouted gateway path
      // hands back. Parsing it as JSON would report zero submissions and hide
      // every work the officer already published.
      { match: DIRECT, response: { json: {} } },
      { match: PROXY, response: { json: proxySummary } },
    ]);

    await expect(fetchShowcaseSummary()).resolves.toEqual(proxySummary);
    expect(calls.map((call) => call.url)).toEqual([
      `${DIRECT}?page=1&pageSize=100`,
      "/api/qwenpaw-creator/showcase/summary",
    ]);
  });

  it("does not report a submission the platform never stored", async () => {
    const { calls } = installMockFetch([
      { match: DIRECT, method: "POST", response: { json: {} } },
      {
        match: `${PROXY}/submissions`,
        method: "POST",
        response: { json: proxySummary },
      },
    ]);

    await expect(submitShowcase(submission)).resolves.toEqual(proxySummary);
    expect(calls.map((call) => call.url)).toEqual([
      DIRECT,
      "/api/qwenpaw-creator/showcase/submissions",
    ]);
  });

  it("refuses a JSON envelope that is not the showcase list", async () => {
    installPlatformFetch([
      { match: DIRECT, response: { json: { data: { unrelated: true } } } },
      { match: PROXY, response: { json: proxySummary } },
    ]);

    await expect(fetchShowcaseSummary()).resolves.toEqual(proxySummary);
  });
});

describe("the officer flag the platform reports", () => {
  /** A documented list envelope carrying `is_experience_officer` in `data`. */
  function flagged(flag: unknown, items: unknown[] = [row()]) {
    return {
      request_id: "req-1",
      data: {
        items,
        total: items.length,
        page: 1,
        page_size: 100,
        is_experience_officer: flag,
      },
      meta: {},
    };
  }

  it("passes a false flag through instead of claiming officer status", async () => {
    installPlatformFetch([
      { match: DIRECT, response: { json: flagged(false) } },
    ]);

    const summary = await fetchShowcaseSummary();

    // Not a gate - submissions are open to any signed-in account - but the
    // summary must not assert something the platform just contradicted.
    expect(summary.is_experience_officer).toBe(false);
    expect(summary.submissions).toHaveLength(1);
  });

  it("finds the flag wherever the envelope puts it", async () => {
    const shapes: Array<[string, unknown]> = [
      [
        "top level",
        {
          request_id: "req-1",
          data: { items: [row()], total: 1, page: 1, page_size: 100 },
          is_experience_officer: false,
          meta: {},
        },
      ],
      [
        "meta",
        {
          request_id: "req-1",
          data: { items: [row()], total: 1, page: 1, page_size: 100 },
          meta: { is_experience_officer: false },
        },
      ],
      [
        "first row",
        {
          request_id: "req-1",
          data: {
            items: [row({ is_experience_officer: false })],
            total: 1,
            page: 1,
            page_size: 100,
          },
          meta: {},
        },
      ],
    ];
    for (const [label, payload] of shapes) {
      installPlatformFetch([{ match: DIRECT, response: { json: payload } }]);
      const summary = await fetchShowcaseSummary();
      expect(summary.is_experience_officer, label).toBe(false);
    }
  });

  it("treats a missing or non-boolean flag as unstated, not as false", async () => {
    installPlatformFetch([
      { match: DIRECT, response: { json: page([row()], 1) } },
    ]);
    await expect(
      fetchShowcaseSummary().then((summary) => summary.is_experience_officer),
    ).resolves.toBe(true);

    // A stringified "false" is a type mismatch, not an answer: defaulting to
    // true keeps the panel visible rather than hiding it on a bad payload.
    installPlatformFetch([
      { match: DIRECT, response: { json: flagged("false") } },
    ]);
    await expect(
      fetchShowcaseSummary().then((summary) => summary.is_experience_officer),
    ).resolves.toBe(true);
  });

  it("keeps the flag a POST reported when only the re-read fails", async () => {
    const created = row({
      id: "new-1",
      video_url: submission.video_url,
      review_status: "pending",
      publish_at: null,
    });
    installPlatformFetch([
      {
        match: DIRECT,
        method: "POST",
        response: {
          json: { data: { ...created, is_experience_officer: false } },
        },
      },
      { match: DIRECT, method: "GET", response: { ok: false, status: 500 } },
    ]);

    const summary = await submitShowcase(submission);

    expect(summary.is_experience_officer).toBe(false);
    expect(summary.submissions.map((entry) => entry.id)).toEqual(["new-1"]);
  });

  it("summarizes with the flag it is handed, defaulting to true", () => {
    expect(summarizeShowcaseItems([], false).is_experience_officer).toBe(false);
    expect(summarizeShowcaseItems([], true).is_experience_officer).toBe(true);
    expect(summarizeShowcaseItems([], null).is_experience_officer).toBe(true);
    expect(summarizeShowcaseItems([]).is_experience_officer).toBe(true);
  });
});

describe("the pre-submit link check", () => {
  const accepted: Array<[string, string]> = [
    ["douyin", "https://www.douyin.com/video/7715373928051825339"],
    ["douyin", "https://v.douyin.com/VDjwY3y7750/"],
    [
      "douyin",
      "https://www.iesdouyin.com/share/video/7715373928051825339/?region=CN",
    ],
    ["bilibili", "https://www.bilibili.com/video/BV1TACczGEoD"],
    ["bilibili", "https://b23.tv/axOt9ay"],
    ["bilibili", "https://bili2233.cn/1pxvY95"],
    ["bilibili", "https://bili23.cn/axOt9ay"],
    ["bilibili", "https://bili22.cn/axOt9ay"],
    ["bilibili", "https://bili33.cn/axOt9ay"],
    ["wechat_channels", "https://weixin.qq.com/sph/A9uQNd1VGn"],
    ["xiaohongshu", "https://xhslink.com/o/5hgiKg7cegV"],
    [
      "xiaohongshu",
      "https://www.xiaohongshu.com/discovery/item/6af7b78f000000002b03de2f?xsec_source=app_share&xsec_token=CBW8kYL1zfsm_W7phwul5T68qxR-7nOTqkoT7pRHfdVdo%3D",
    ],
  ];

  it.each(accepted)("accepts %s %s", (platform, url) => {
    expect(checkVideoUrl(platform, url)).toEqual({ ok: true });
  });

  const rejected: Array<[string, string, string]> = [
    [
      "douyin",
      "https://www.bilibili.com/video/BV1TACczGEoD",
      "urlPlatformMismatch",
    ],
    [
      "xiaohongshu",
      "https://www.douyin.com/video/7715373928051825339",
      "urlPlatformMismatch",
    ],
    [
      "wechat_channels",
      "https://www.douyin.com/video/7715373928051825339",
      "urlPlatformMismatch",
    ],
    ["douyin", "https://www.douyin.com/", "urlMissingId"],
    ["bilibili", "https://b23.tv/", "urlMissingId"],
    ["bilibili", "https://bili2233.cn/", "urlMissingId"],
    ["bilibili", "https://bili22.cn/", "urlMissingId"],
    ["bilibili", "https://bili23.cn/", "urlMissingId"],
    ["bilibili", "https://bili33.cn/", "urlMissingId"],
    // Spoofed hosts must not pass the short-link branch: it matches exactly.
    ["bilibili", "https://b23.tv.evil.com/abc", "urlPlatformMismatch"],
    ["bilibili", "https://evilbili2233.cn/abc", "urlPlatformMismatch"],
    // A subdomain of a share domain is not the platform itself: it must not
    // reach the long-path branch through the subdomain-aware host match.
    [
      "bilibili",
      "https://test.bili22.cn/video/BV1TACczGEoD",
      "urlPlatformMismatch",
    ],
    [
      "bilibili",
      "https://test.bili23.cn/video/BV1TACczGEoD",
      "urlPlatformMismatch",
    ],
    [
      "bilibili",
      "https://test.bili33.cn/video/BV1TACczGEoD",
      "urlPlatformMismatch",
    ],
    [
      "bilibili",
      "https://test.bili2233.cn/video/BV1TACczGEoD",
      "urlPlatformMismatch",
    ],
    [
      "bilibili",
      "https://test.b23.tv/video/BV1TACczGEoD",
      "urlPlatformMismatch",
    ],
    [
      "xiaohongshu",
      "https://test.xhslink.com/o/5hgiKg7cegV",
      "urlPlatformMismatch",
    ],
    // A bare explore link has no xsec_token, so the review script cannot read it.
    [
      "xiaohongshu",
      "https://www.xiaohongshu.com/explore/6af7b78f000000002b03de2f",
      "urlXhsTokenRequired",
    ],
    // pc_share tokens are rejected by the risk page even when present.
    [
      "xiaohongshu",
      "https://www.xiaohongshu.com/discovery/item/6af7b78f000000002b03de2f?xsec_source=pc_share&xsec_token=ABGyyIix7THub3TGYRYRgrcVH",
      "urlXhsTokenRequired",
    ],
    ["douyin", "not a url", "urlInvalid"],
    ["douyin", "ftp://v.douyin.com/abc", "urlInvalid"],
  ];

  it.each(rejected)("rejects %s %s as %s", (platform, url, issue) => {
    expect(checkVideoUrl(platform, url)).toEqual({ ok: false, issue });
  });

  it("lets an unlisted platform through after the scheme check", () => {
    expect(checkVideoUrl("other", "https://example.com/x")).toEqual({
      ok: true,
    });
  });
});

describe("duplicate-link canonicalisation", () => {
  it("folds scheme and host but keeps the path case-sensitive", () => {
    expect(
      normalizeVideoUrl("HTTPS://WWW.BILIBILI.COM/video/BV1TACczGEoD/"),
    ).toBe("https://www.bilibili.com/video/BV1TACczGEoD");
  });

  it("keeps two BV codes that differ only by case apart", () => {
    expect(
      normalizeVideoUrl("https://www.bilibili.com/video/BV1TACczGEoD"),
    ).not.toBe(
      normalizeVideoUrl("https://www.bilibili.com/video/bv1tacczgeod"),
    );
  });

  it("still folds input that is not an absolute URL", () => {
    expect(normalizeVideoUrl("  WWW.Bilibili.COM/Video/BV1TACczGEoD  ")).toBe(
      "www.bilibili.com/video/bv1tacczgeod",
    );
  });
});
