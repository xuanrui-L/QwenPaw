import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { beforeEach, describe, expect, it, vi } from "vitest";

/**
 * The submit dialog only guards the link shape before the request leaves the
 * browser: platform/host match, work-id presence and the Xiaohongshu token
 * rule. These tests pin the user-visible feedback for a wrong link, including
 * the "open link to check" affordance, and that nothing is submitted.
 */

const { submitMock } = vi.hoisted(() => ({ submitMock: vi.fn() }));

vi.mock("@/store/showcaseStore", () => ({
  useShowcaseStore: (
    selector: (state: { submit: unknown; submitting: boolean }) => unknown,
  ) => selector({ submit: submitMock, submitting: false }),
}));

vi.mock("@/api/creator/showcase", async (importOriginal) => {
  const actual = await importOriginal<
    typeof import("@/api/creator/showcase")
  >();
  return { ...actual, fetchSubmittedVideoUrls: vi.fn(async () => []) };
});

import ShowcaseSubmitModal from "../ShowcaseSubmitModal";

const BILIBILI = "https://www.bilibili.com/video/BV1TACczGEoD";
const DOUYIN = "https://www.douyin.com/video/7715373928051825339";
const XHS_BARE = "https://www.xiaohongshu.com/explore/6af7b78f000000002b03de2f";

function renderModal() {
  return render(
    <ConfigProvider theme={{ token: { motion: false } }}>
      <ShowcaseSubmitModal onClose={() => {}} />
    </ConfigProvider>,
  );
}

/** Pick a platform in the antd Select, then type the link. */
async function fill(platformLabel: string, url: string) {
  const combo = screen.getByRole("combobox");
  fireEvent.mouseDown(combo);
  const option = await screen.findByText(platformLabel);
  fireEvent.click(option);
  fireEvent.change(screen.getByPlaceholderText("https://…"), {
    target: { value: url },
  });
}

async function submitForm() {
  fireEvent.click(screen.getByRole("button", { name: /提交/ }));
}

describe("ShowcaseSubmitModal link check", () => {
  beforeEach(() => submitMock.mockReset());

  it("blocks a link that belongs to another platform and offers to open it", async () => {
    renderModal();
    await fill("抖音", BILIBILI);

    await submitForm();

    expect(
      await screen.findByText(
        "这段链接和所选平台不一致，请核对平台或重新复制链接",
      ),
    ).toBeInTheDocument();
    expect(submitMock).not.toHaveBeenCalled();
    expect(screen.getByText("打开链接核对").closest("a")).toHaveAttribute(
      "href",
      BILIBILI,
    );
  });

  it("asks for an app-shared Xiaohongshu link when the token is missing", async () => {
    renderModal();
    await fill("小红书", XHS_BARE);

    await submitForm();

    expect(
      await screen.findByText(
        "小红书请用 App「分享 → 复制链接」，网页版复制的链接无法完成核验",
      ),
    ).toBeInTheDocument();
    expect(submitMock).not.toHaveBeenCalled();
  });

  it("submits once the link names the selected platform and one work", async () => {
    submitMock.mockResolvedValue({ ok: true });
    renderModal();
    await fill("抖音", DOUYIN);

    await submitForm();

    await waitFor(() => expect(submitMock).toHaveBeenCalledTimes(1));
    expect(submitMock).toHaveBeenCalledWith({
      publish_platform: "douyin",
      video_url: DOUYIN,
      remark: undefined,
    });
  });

  it("explains a link without a scheme instead of disabling submit", async () => {
    renderModal();
    await fill("抖音", "www.douyin.com/video/1");

    await submitForm();

    expect(await screen.findByText("请填写有效的视频链接")).toBeInTheDocument();
    expect(submitMock).not.toHaveBeenCalled();
  });

  it("asks for the platform when only a link is filled in", async () => {
    renderModal();
    fireEvent.change(screen.getByPlaceholderText("https://…"), {
      target: { value: DOUYIN },
    });

    await submitForm();

    expect(await screen.findByText("请先选择发布平台")).toBeInTheDocument();
    expect(submitMock).not.toHaveBeenCalled();
  });

  it("surfaces the platform rule text instead of a generic failure", async () => {
    submitMock.mockResolvedValue({
      ok: false,
      reason: "error",
      message: "当前账号未绑定邮箱，无法提交作品",
    });
    renderModal();
    await fill("抖音", DOUYIN);

    await submitForm();

    expect(
      await screen.findByText("当前账号未绑定邮箱，无法提交作品"),
    ).toBeInTheDocument();
  });
});
