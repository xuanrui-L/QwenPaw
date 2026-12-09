import { expect, it } from "vitest";
import { render } from "@testing-library/react";
import { QRCode } from "antd";
import qrcodegen from "nayuki-qr-code-generator";
import { qrDisplaySize } from "./AssetDownload";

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
];

it.each(urls)("snaps QR display size to whole pixels per module", (url) => {
  const cells =
    qrcodegen.QrCode.encodeText(url, qrcodegen.QrCode.Ecc.LOW).size + 8;
  const size = qrDisplaySize(url);
  expect(size % cells).toBe(0);
  expect(size / cells).toBeGreaterThanOrEqual(2);
  expect(size).toBeLessThanOrEqual(Math.max(336, 2 * cells));
});

it.each(urls)("renders antd QR at whole pixels per module", (url) => {
  const size = qrDisplaySize(url);
  const { container } = render(
    <QRCode type="svg" value={url} size={size} marginSize={4} errorLevel="L" />,
  );
  const svg = container.querySelector("svg");
  expect(svg).not.toBeNull();
  const viewBox = (svg?.getAttribute("viewBox") ?? "").split(" ").map(Number);
  expect(viewBox[2]).toBeGreaterThan(0);
  expect(Number(svg?.getAttribute("width"))).toBe(size);
  expect(size % viewBox[2]).toBe(0);
});
