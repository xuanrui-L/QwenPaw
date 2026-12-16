import { render, screen } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { describe, expect, it } from "vitest";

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
