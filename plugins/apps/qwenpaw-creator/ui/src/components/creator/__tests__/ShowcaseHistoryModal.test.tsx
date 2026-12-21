import { render, screen } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ShowcaseSubmissionRecord } from "@/api/creator/showcase";

import ShowcaseHistoryModal from "../ShowcaseHistoryModal";

/**
 * A rejected bucket explains itself once at the group header: the reason is the
 * same fixed copy for every entry, so repeating it per row only adds noise.
 */

function row(
  overrides: Partial<ShowcaseSubmissionRecord> = {},
): ShowcaseSubmissionRecord {
  return {
    id: "sub-1",
    publish_platform: "bilibili",
    video_url: "https://b23.tv/axOt9ay",
    review_status: "rejected",
    like_count: 0,
    is_high_quality: false,
    publish_at: "2026-12-01T10:00:00+08:00",
    created_at: "2026-12-01T10:00:00+08:00",
    ...overrides,
  };
}

function renderModal(submissions: ShowcaseSubmissionRecord[]) {
  return render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <ShowcaseHistoryModal submissions={submissions} onClose={() => {}} />
    </ConfigProvider>,
  );
}

// Bucketing ages rows against the clock, so pin it: hardcoded fixtures
// must stay in their intended buckets instead of expiring for real one
// month after this file was written. Only Date is faked - antd's motion
// and rc-util keep their real schedulers.
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-12-21T12:00:00"));
});

afterEach(() => {
  vi.useRealTimers();
});

describe("ShowcaseHistoryModal rejected group", () => {
  it("shows the reason once for two rejected entries", () => {
    renderModal([row(), row({ id: "sub-2" })]);

    const reasons = screen.getAllByText(/未通过审核/);
    expect(reasons).toHaveLength(1);
    // The copy must keep offering the caption declaration as the topic
    // alternative: the review script accepts the very same phrase.
    expect(reasons[0]).toHaveTextContent("本视频由QwenPaw-Creator制作");
  });

  it("does not show the reason for a passed-only history", () => {
    renderModal([row({ review_status: "passed" })]);

    expect(screen.queryByText(/未通过审核/)).toBeNull();
  });
});

/**
 * The 14/30-day windows count from the publish time while the row's
 * prominent date used to be the submit time - officers whose video aged
 * out read the fresh submit date as "still eligible". Both dates now
 * carry labels, the publish one with its age, and the list pins the rule
 * above the groups.
 */
describe("ShowcaseHistoryModal publish time", () => {
  it("labels the submit date and the publish date with its age", () => {
    renderModal([
      row({
        review_status: "passed",
        publish_at: "2026-11-19T10:00:00",
        created_at: "2026-12-14T09:00:00",
      }),
    ]);

    expect(screen.getByText(/^提交/)).toBeInTheDocument();
    const published = screen.getByText(/^发布/);
    expect(published).toHaveTextContent("天前");
  });

  it("falls back to the pending copy when publish_at is absent", () => {
    renderModal([row({ publish_at: null })]);

    expect(screen.getByText("发布时间暂未记录")).toBeInTheDocument();
    expect(screen.queryByText(/^发布 /)).toBeNull();
  });

  it("pins the window rule to the publish time above the groups", () => {
    renderModal([row()]);

    expect(screen.getByText(/计入窗口按视频发布时间计算/)).toBeInTheDocument();
  });
});

/**
 * A passed work whose publish time aged past the 30-day window is frozen by
 * the platform (likes, status, publish time stop updating) and can never
 * count again, so it gets its own archive bucket instead of sitting under a
 * green "passed" tag next to live works.
 */
describe("ShowcaseHistoryModal expired bucket", () => {
  it("buckets a passed work older than 30 days as expired", () => {
    renderModal([
      row({
        review_status: "passed",
        is_high_quality: true,
        publish_at: "2026-11-19T10:00:00",
      }),
      row({
        id: "sub-2",
        review_status: "passed",
        is_high_quality: true,
        publish_at: "2026-12-01T10:00:00",
      }),
    ]);

    expect(screen.getByText("超 30 天（不再更新）")).toBeInTheDocument();
    expect(screen.getByText("通过（高质量视频）")).toBeInTheDocument();
    expect(
      screen.getByText(/平台不再进行审核与相关数据更新/),
    ).toBeInTheDocument();
  });

  it("keeps a recent pending work without a publish time live", () => {
    renderModal([row({ review_status: "pending", publish_at: null })]);

    expect(screen.queryByText("超 30 天（不再更新）")).toBeNull();
    expect(screen.getByText("审核中")).toBeInTheDocument();
  });

  it("ages a publish-less row by its submit time", () => {
    renderModal([
      row({
        review_status: "pending",
        publish_at: null,
        created_at: "2026-11-19T09:00:00",
      }),
    ]);

    expect(screen.getByText("超 30 天（不再更新）")).toBeInTheDocument();
    expect(screen.queryByText("审核中")).toBeNull();
  });

  it("keeps an old rejected work in the rejected bucket", () => {
    renderModal([row({ publish_at: null, created_at: "2026-11-19T09:00:00" })]);

    expect(screen.getByText("不通过")).toBeInTheDocument();
    expect(screen.queryByText("超 30 天（不再更新）")).toBeNull();
  });
});
