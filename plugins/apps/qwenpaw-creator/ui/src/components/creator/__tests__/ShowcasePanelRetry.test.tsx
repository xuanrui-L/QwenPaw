import { act, render } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { beforeEach, describe, expect, it, vi } from "vitest";

/**
 * The retry budget has to survive *late* failures. A rejection lands after
 * the store already moved back to `loading`, so an effect that resets the
 * counter on any non-error status would restart the budget each cycle and
 * retry forever. The sibling test file pins the visibility gate with a mocked
 * store; this one drives the real store with a delayed rejection.
 */

const { fetchSummary } = vi.hoisted(() => ({ fetchSummary: vi.fn() }));

vi.mock("@/api/creator/showcase", async (importOriginal) => {
  const actual = await importOriginal<
    typeof import("@/api/creator/showcase")
  >();
  return { ...actual, fetchShowcaseSummary: fetchSummary };
});

import { useShowcaseStore } from "@/store/showcaseStore";
import ShowcasePanel from "../ShowcasePanel";

describe("ShowcasePanel retry budget", () => {
  beforeEach(() => {
    useShowcaseStore.setState({ status: "idle", summary: null });
    fetchSummary.mockReset();
  });

  it("stops after three retries when rejections arrive late", async () => {
    vi.useFakeTimers();
    try {
      fetchSummary.mockImplementation(
        () =>
          new Promise((_resolve, reject) => {
            setTimeout(() => reject(new Error("platform down")), 100);
          }),
      );

      render(
        <ConfigProvider theme={{ token: { motion: false } }}>
          <ShowcasePanel />
        </ConfigProvider>,
      );

      // One cycle is a 100ms rejection plus the 4s retry delay, so 60s of
      // virtual time covers far more than three retries when the budget is
      // unbounded.
      for (let step = 0; step < 60; step += 1) {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(1000);
        });
      }

      // The initial read plus at most three retries; a reset-on-loading bug
      // keeps growing this count for as long as the timers advance.
      expect(fetchSummary.mock.calls.length).toBeGreaterThanOrEqual(2);
      expect(fetchSummary.mock.calls.length).toBeLessThanOrEqual(4);
    } finally {
      vi.useRealTimers();
    }
  });
});
