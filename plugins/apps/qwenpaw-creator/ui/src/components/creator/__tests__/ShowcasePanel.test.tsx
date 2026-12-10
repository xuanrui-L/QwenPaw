import { act, render } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { describe, expect, it, vi } from "vitest";
import type { ShowcaseSummary } from "@/api/creator/showcase";

/**
 * Visibility rides the platform's own read: `data.is_experience_officer` on
 * GET /api/v1/experience-officer/videos. Only an explicit false hides the
 * panel; a missing flag stays visible because submissions never required
 * officer status.
 */

const { storeState } = vi.hoisted(() => ({
  storeState: { current: {} as Record<string, unknown> },
}));

vi.mock("@/store/showcaseStore", () => ({
  useShowcaseStore: (selector: (state: Record<string, unknown>) => unknown) =>
    selector(storeState.current),
}));

import ShowcasePanel from "../ShowcasePanel";

function summary(isOfficer: boolean): ShowcaseSummary {
  return {
    is_experience_officer: isOfficer,
    conditions: { normal: { met: false }, high_quality: { met: false } },
    speedup: { unlocked: false },
    submissions: [],
  };
}

function renderPanel(isOfficer: boolean) {
  storeState.current = {
    status: "ready",
    summary: summary(isOfficer),
    load: vi.fn(),
    refresh: vi.fn(),
  };
  return render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <ShowcasePanel />
    </ConfigProvider>,
  );
}

describe("ShowcasePanel officer gate", () => {
  it("hides the panel when the platform reports false", () => {
    const { container } = renderPanel(false);
    expect(container.querySelector("[data-showcase-panel]")).toBeNull();
  });

  it("renders the panel when the platform reports true", () => {
    const { container } = renderPanel(true);
    expect(container.querySelector("[data-showcase-panel]")).not.toBeNull();
  });
});

describe("ShowcasePanel failed read", () => {
  it("re-reads on its own instead of staying blank for the session", () => {
    vi.useFakeTimers();
    const load = vi.fn();
    storeState.current = {
      status: "error",
      summary: null,
      load,
      refresh: vi.fn(),
    };
    try {
      const { container } = render(
        <ConfigProvider theme={{ token: { motion: false } }}>
          <ShowcasePanel />
        </ConfigProvider>,
      );
      // Nothing is drawn while the read is failing - the panel stays hidden.
      expect(container.querySelector("[data-showcase-panel]")).toBeNull();
      expect(load).toHaveBeenCalledTimes(1);

      act(() => {
        vi.advanceTimersByTime(4000);
      });

      expect(load).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});
