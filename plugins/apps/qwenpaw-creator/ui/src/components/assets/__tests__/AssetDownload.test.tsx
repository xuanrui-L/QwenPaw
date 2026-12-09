import { afterEach, expect, it, vi } from "vitest";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { QRCode } from "antd";
import qrcodegen from "nayuki-qr-code-generator";
import i18n from "@/i18n";
import * as downloadApi from "@/api/creator/assetDownload";
import {
  AssetDownloadButton,
  AssetDownloadProvider,
  qrDisplaySize,
} from "../AssetDownload";

const PAGE =
  "https://platform-oss.agentscope.io/qwenpaw-creator/download/index_v2.html";
const signedUrl =
  "https://bucket.oss-cn-hangzhou.aliyuncs.com/p/assets/cut.mp4?Expires=1765300000&OSSAccessKeyId=LTAI5tTest&Signature=abc%3D&response-content-disposition=attachment";
const urls = [
  `${PAGE}#type=image&name=a.png&size=1&url=https://x.example/a.png`,
  `${PAGE}#type=video&name=cut.mp4&size=4321&url=${signedUrl}`,
  `${PAGE}#type=video&name=${encodeURIComponent(
    "第12镜 夜晚街道.mp4",
  )}&size=48372915&url=${signedUrl}&token=${"x".repeat(1200)}`,
  `${PAGE}#url=${"a".repeat(2953 - `${PAGE}#url=`.length)}`,
];

afterEach(() => {
  vi.restoreAllMocks();
});

it.each(urls)("snaps QR display size to whole pixels per module", (url) => {
  const cells =
    qrcodegen.QrCode.encodeText(url, qrcodegen.QrCode.Ecc.LOW).size + 8;
  const size = qrDisplaySize(url);
  expect(size % cells).toBe(0);
  expect(size / cells).toBeGreaterThanOrEqual(2);
  expect(size).toBeLessThanOrEqual(Math.max(336, 2 * cells));
});

it.each([1, 1.25, 1.5, 2, 2.75])(
  "holds whole device pixels per module at DPR %s",
  (dpr) => {
    const url = urls[2];
    const cells =
      qrcodegen.QrCode.encodeText(url, qrcodegen.QrCode.Ecc.LOW).size + 8;
    const size = qrDisplaySize(url, dpr);
    const devicePxPerModule = (size * dpr) / cells;
    expect(
      Math.abs(devicePxPerModule - Math.round(devicePxPerModule)),
    ).toBeLessThan(1e-9);
    expect(Math.round(devicePxPerModule)).toBeGreaterThanOrEqual(2);
  },
);

it.each(urls)(
  "keeps the antd wrapper from shrinking the svg (prop contract)",
  (url) => {
    const size = qrDisplaySize(url);
    const { container } = render(
      <QRCode
        type="svg"
        value={url}
        size={size}
        marginSize={4}
        errorLevel="L"
        bordered={false}
        style={{ padding: 0, border: "none" }}
      />,
    );
    const root = container.querySelector(".ant-qrcode") as HTMLElement;
    expect(root).not.toBeNull();
    expect(root.style.padding).toBe("0px");
    expect(root.style.borderStyle).toBe("none");
    const svg = container.querySelector("svg");
    expect(svg).not.toBeNull();
    const viewBox = (svg?.getAttribute("viewBox") ?? "").split(" ").map(Number);
    expect(viewBox[2]).toBeGreaterThan(0);
    expect(Number(svg?.getAttribute("width"))).toBe(size);
    expect(size % viewBox[2]).toBe(0);
  },
);

it("fits the v40-L byte limit exactly and throws beyond it", () => {
  const base = `${PAGE}#url=`;
  expect(qrDisplaySize(base + "a".repeat(2953 - base.length))).toBeGreaterThan(
    0,
  );
  expect(() => qrDisplaySize(base + "a".repeat(2954 - base.length))).toThrow();
});

it("renders the dialog QR so the wrapper cannot shrink the svg", async () => {
  const url = urls[2];
  vi.spyOn(downloadApi, "generateAssetDownload").mockResolvedValue({
    url,
    directUrl: "https://files.example/cut.mp4",
    expiresAt: Date.now() + 86_400_000,
  });
  const asset = { kind: "artifact" as const, versionId: "cut:v1", name: "cut" };
  const { container } = render(
    <AssetDownloadProvider projectId="p" review={false}>
      <AssetDownloadButton asset={asset} />
    </AssetDownloadProvider>,
  );
  fireEvent.click(container.querySelector("[data-asset-download]")!);
  const dialog = await screen.findByRole("dialog");
  await waitFor(() => {
    expect(dialog.querySelector(".ant-qrcode")).not.toBeNull();
  });
  const root = dialog.querySelector(".ant-qrcode") as HTMLElement;
  expect(root.style.padding).toBe("0px");
  expect(root.style.borderStyle).toBe("none");
  const svg = root.querySelector("svg");
  expect(svg).not.toBeNull();
  const viewBox = (svg?.getAttribute("viewBox") ?? "").split(" ").map(Number);
  expect(Number(svg?.getAttribute("width"))).toBe(qrDisplaySize(url));
  expect(qrDisplaySize(url) % viewBox[2]).toBe(0);
});

it("falls back to the direct link when the URL exceeds QR capacity", async () => {
  const overCapacity = `${PAGE}#url=${"a".repeat(
    2954 - `${PAGE}#url=`.length,
  )}`;
  vi.spyOn(downloadApi, "generateAssetDownload").mockResolvedValue({
    url: overCapacity,
    directUrl: "https://files.example/cut.mp4",
    expiresAt: Date.now() + 86_400_000,
  });
  const asset = { kind: "artifact" as const, versionId: "cut:v1", name: "cut" };
  const { container } = render(
    <AssetDownloadProvider projectId="p" review={false}>
      <AssetDownloadButton asset={asset} />
    </AssetDownloadProvider>,
  );
  fireEvent.click(container.querySelector("[data-asset-download]")!);
  const dialog = await screen.findByRole("dialog");
  expect(
    await within(dialog).findByText(i18n.t("assetDownload.tooLong")),
  ).toBeInTheDocument();
  expect(dialog.querySelector(".ant-qrcode")).toBeNull();
  expect(
    dialog.querySelector('a[href="https://files.example/cut.mp4"]'),
  ).not.toBeNull();
});
