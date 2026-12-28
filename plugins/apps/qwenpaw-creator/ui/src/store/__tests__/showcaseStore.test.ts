import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchShowcaseSummary,
  submitShowcase,
  type ShowcaseSummary,
} from "@/api/creator/showcase";
import { useShowcaseStore } from "@/store/showcaseStore";

/**
 * The history dialog reads `summary.submissions`, and `load` short-circuits once
 * the store is ready, so these tests pin the refresh contract: re-read on
 * demand, never blank the panel while doing it, and keep the last good list when
 * a re-read fails.
 *
 * The transport is mocked out on purpose. Which of the two paths answers - the
 * browser talking to the platform directly, or the Creator backend's proxy - is
 * `api/creator/showcase`'s business and is covered by its own tests. What the
 * store owes the panel is identical either way.
 */

vi.mock("@/api/creator/showcase", async (importOriginal) => {
  const actual = await importOriginal<
    typeof import("@/api/creator/showcase")
  >();
  return { ...actual, fetchShowcaseSummary: vi.fn(), submitShowcase: vi.fn() };
});

const readSummary = vi.mocked(fetchShowcaseSummary);
const submitWork = vi.mocked(submitShowcase);

const store = () => useShowcaseStore.getState();

function summaryWith(ids: string[]): ShowcaseSummary {
  return {
    is_experience_officer: true,
    conditions: { normal: { met: false }, high_quality: { met: false } },
    speedup: { unlocked: false },
    submissions: ids.map((id) => ({
      id,
      publish_platform: "douyin",
      video_url: `https://www.douyin.com/video/${id}`,
      review_status: "pending",
      like_count: 0,
      is_high_quality: false,
      publish_at: null,
      created_at: "2026-12-01T10:00:00",
    })),
  };
}

function submittedIds(): string[] {
  return (store().summary?.submissions ?? []).map((row) => row.id);
}

beforeEach(() => {
  readSummary.mockReset();
  submitWork.mockReset();
  useShowcaseStore.setState({
    status: "idle",
    summary: null,
    submitting: false,
    refreshing: false,
  });
});

describe("useShowcaseStore.refresh", () => {
  it("keeps status ready mid-flight so an open dialog is not unmounted", async () => {
    let release: (value: ShowcaseSummary) => void = () => {};
    readSummary.mockImplementation(
      () =>
        new Promise<ShowcaseSummary>((resolve) => {
          release = resolve;
        }),
    );
    useShowcaseStore.setState({
      status: "ready",
      summary: summaryWith(["sub-1"]),
    });

    const pending = store().refresh();
    // ShowcasePanel returns null unless status is "ready", so a refresh that
    // dropped back to "loading" would blank the panel and the dialog with it.
    expect(store().status).toBe("ready");
    expect(store().refreshing).toBe(true);

    release(summaryWith(["sub-2"]));
    await pending;

    expect(store().refreshing).toBe(false);
    expect(submittedIds()).toEqual(["sub-2"]);
  });

  it("keeps the last good summary when the re-read fails", async () => {
    readSummary.mockRejectedValue(new Error("offline"));
    useShowcaseStore.setState({
      status: "ready",
      summary: summaryWith(["sub-1"]),
    });

    await store().refresh();

    // A stale list the officer can still read beats a blanked-out panel.
    expect(store().status).toBe("ready");
    expect(submittedIds()).toEqual(["sub-1"]);
    expect(store().refreshing).toBe(false);
  });

  it("re-reads what load refuses to, once the store is ready", async () => {
    readSummary.mockResolvedValue(summaryWith(["sub-2"]));
    useShowcaseStore.setState({
      status: "ready",
      summary: summaryWith(["sub-1"]),
    });

    await store().load();
    expect(readSummary).not.toHaveBeenCalled();

    await store().refresh();
    expect(readSummary).toHaveBeenCalledTimes(1);
    expect(submittedIds()).toEqual(["sub-2"]);
  });
});

describe("useShowcaseStore.load", () => {
  it("settles to error without throwing when neither transport answers", async () => {
    readSummary.mockRejectedValue(new Error("off-platform"));

    await expect(store().load()).resolves.toBeUndefined();

    // The panel renders nothing on `error`; the failure must never reach the
    // component or take the rest of the Credits popover down with it.
    expect(store().status).toBe("error");
    expect(store().summary).toBeNull();
  });

  it("shares one in-flight read between two mounts", async () => {
    let release: (value: ShowcaseSummary) => void = () => {};
    readSummary.mockImplementation(
      () =>
        new Promise<ShowcaseSummary>((resolve) => {
          release = resolve;
        }),
    );

    const first = store().load();
    const second = store().load();
    release(summaryWith(["sub-1"]));
    await Promise.all([first, second]);

    // The popover mounts the panel every time it opens; two overlapping reads
    // of the same list would cost the platform two paged fetches.
    expect(readSummary).toHaveBeenCalledTimes(1);
    expect(submittedIds()).toEqual(["sub-1"]);
  });
});

describe("useShowcaseStore.submit", () => {
  it("keeps a platform business message for the dialog", async () => {
    // Direct platform calls throw PlatformShowcaseError, whose text lives on
    // `message` and whose code is the platform's own - the dialog must show
    // that text instead of a generic failure.
    submitWork.mockRejectedValue(
      Object.assign(new Error("当前账号未绑定邮箱，无法提交作品"), {
        code: "ASP.COMM.INVALID_REQUEST",
      }),
    );

    const outcome = await store().submit({
      publish_platform: "douyin",
      video_url: "https://www.douyin.com/video/1",
    });

    expect(outcome).toEqual({
      ok: false,
      reason: "error",
      message: "当前账号未绑定邮箱，无法提交作品",
    });
  });
});
