/**
 * Experience-officer published-works showcase.
 *
 * Two transports share one contract:
 *
 * 1. **Browser-direct** - platform deployments. Creator runs as a container on
 *    a QwenPaw subdomain where the platform authenticates the *browser* with
 *    the `console_token` cookie, while the backend holds no platform identity
 *    and the platform refuses its login JWT (see `./platform.ts`). So the
 *    browser reads and submits works itself, exactly like the Credits ring does.
 *
 * 2. **Backend proxy** - self-hosted. A locally installed QwenPaw host owns the
 *    Platform login and exposes `/api/qwenpaw-creator/showcase/*`, where the
 *    paging and the tier arithmetic live in that shape.
 *
 * Direct is tried first. When the subdomain gateway neither routes the path
 * (404) nor accepts the cookie for it (401/403), the call falls back to the
 * proxy, so one bundle serves both shapes. A business failure - a 429 rate
 * limit, a 409 duplicate - is never replayed against the other transport: it
 * came from a request that demonstrably reached the platform.
 */

import { creatorRequest, CreatorHttpError, jsonBody } from "./client";

/** Review outcome as returned by the platform. */
export type ReviewStatus = "pending" | "passed" | "rejected";

/**
 * Badge bucket for the history list: a passed review is split in two by
 * `is_high_quality`, which the platform computes (passed and like_count >= 50);
 * a work whose freeze clock (publish time, or submit time while that is
 * missing) aged past the 30-day window forms its own frozen `expired` bucket.
 */
export type ReviewDisplay =
  | "passed_normal"
  | "passed_high_quality"
  | "rejected"
  | "pending"
  | "expired";

/**
 * Derive the display bucket from the platform's three-way status.
 *
 * A work past the 30-day window lands in `expired` - the platform froze it
 * (likes, status, publish time stop updating), so it can never count toward a
 * condition again; keeping it under a green "passed" tag is what made officers
 * think it still unlocked the tier. The freeze check runs before the status
 * branch whatever the verdict, so an old rejection archives here as well and
 * the rejected bucket keeps only recent, still-actionable ones.
 */
export function reviewDisplayOf(item: ShowcaseSubmissionRecord): ReviewDisplay {
  if (isShowcaseExpired(item)) return "expired";
  if (item.review_status === "passed") {
    return item.is_high_quality ? "passed_high_quality" : "passed_normal";
  }
  return item.review_status;
}

/**
 * Whether each showcase condition is currently satisfied. The panel shows only
 * met / not-met (no numbers), per the agreed design.
 */
export interface ShowcaseConditions {
  /** Standard: at least one approved video published in the recent window. */
  normal: { met: boolean };
  /** High-quality: an approved recent video whose likes clear the threshold. */
  high_quality: { met: boolean };
}

/**
 * Video-model speed-up entitlement. Unlocks automatically once the high-quality
 * condition is met - no manual claim.
 */
export interface ShowcaseSpeedup {
  unlocked: boolean;
}

/** One submitted work, mirroring the platform record fields the UI consumes. */
export interface ShowcaseSubmissionRecord {
  id: string;
  publish_platform: string;
  /** Chinese label from the platform; the UI prefers its own i18n mapping. */
  publish_platform_label?: string;
  video_url: string;
  remark?: string;
  review_status: ReviewStatus;
  review_status_label?: string;
  /** External like count, written back by the platform review script. */
  like_count: number;
  /** Server-computed: review_status === "passed" and like_count >= 50. */
  is_high_quality: boolean;
  /** ISO timestamp on the external platform; null until the script writes it. */
  publish_at: string | null;
  /** ISO timestamp of when the work was submitted here. */
  created_at: string;
}

export interface ShowcaseSummary {
  is_experience_officer: boolean;
  conditions: ShowcaseConditions;
  speedup: ShowcaseSpeedup;
  /** Newest first; drives the "view submitted" history list. */
  submissions: ShowcaseSubmissionRecord[];
}

export interface ShowcaseSubmission {
  publish_platform: string;
  video_url: string;
  remark?: string;
}

/** Platforms offered in the submit dialog (the API accepts more for now). */
export const SHOWCASE_PLATFORMS = [
  "douyin",
  "bilibili",
  "xiaohongshu",
  "wechat_channels",
] as const;

/** i18n key per platform. */
export const PLATFORM_LABEL_KEY: Record<string, string> = {
  douyin: "showcase.platformDouyin",
  bilibili: "showcase.platformBilibili",
  xiaohongshu: "showcase.platformXiaohongshu",
  wechat_channels: "showcase.platformWechatChannels",
};

/** Platform error code for a duplicate video link. */
export const DUPLICATE_VIDEO_URL = "ASP.BIZ.EXPERIENCE_OFFICER_VIDEO_DUPLICATE";

/**
 * Canonical form for duplicate detection: trimmed, trailing slashes dropped,
 * scheme and host lower-cased. The path keeps its case because platform ids
 * are case-sensitive - Bilibili BV codes differ only by case - so folding it
 * would merge two different works into one duplicate.
 */
export function normalizeVideoUrl(url: string): string {
  const trimmed = url.trim().replace(/\/+$/, "");
  try {
    const parsed = new URL(trimmed);
    // The URL parser already folds scheme and host; path and query are
    // carried through verbatim.
    return `${parsed.protocol}//${parsed.host}${parsed.pathname}${parsed.search}`;
  } catch {
    // Not an absolute URL: keep the old forgiving behaviour.
    return trimmed.toLowerCase();
  }
}

/**
 * Host allow-list plus the path shapes that identify one published work.
 *
 * Short-link hosts are matched exactly and live only in `shortHosts`: keeping
 * them out of `hosts` stops a subdomain of a share domain from reaching the
 * long-path branch, which is how `https://test.bili22.cn/video/BV...` would
 * otherwise pass.
 */
const VIDEO_URL_RULES: Record<
  (typeof SHOWCASE_PLATFORMS)[number],
  { hosts: string[]; shortHosts?: string[]; idPatterns: RegExp[] }
> = {
  douyin: {
    hosts: ["douyin.com", "iesdouyin.com"],
    // v.douyin.com/{code}: the share code is the whole path.
    shortHosts: ["v.douyin.com"],
    idPatterns: [/\/video\/\d{6,}/, /\/note\/\d{6,}/],
  },
  bilibili: {
    // bili22/23/33/2233.cn are the APP-share short domains alongside b23.tv.
    hosts: ["bilibili.com"],
    shortHosts: [
      "b23.tv",
      "bili22.cn",
      "bili23.cn",
      "bili33.cn",
      "bili2233.cn",
    ],
    idPatterns: [/\/video\/(?:BV[0-9A-Za-z]{10}|av\d+)/i],
  },
  xiaohongshu: {
    hosts: ["xiaohongshu.com"],
    shortHosts: ["xhslink.com"],
    idPatterns: [/\/(?:explore|discovery\/item|item)\/[0-9a-f]{16,}/i],
  },
  wechat_channels: {
    hosts: ["weixin.qq.com"],
    idPatterns: [/\/sph\/[A-Za-z0-9_-]{4,}/],
  },
};

/** Why a link cannot be accepted, mapped to a `showcase.url*` i18n key. */
export type VideoUrlIssue =
  | "urlInvalid"
  | "urlPlatformMismatch"
  | "urlMissingId"
  | "urlXhsTokenRequired";

export interface VideoUrlCheck {
  ok: boolean;
  issue?: VideoUrlIssue;
}

/**
 * Pre-submit check that only needs the browser: scheme, platform/host match
 * and whether the link still identifies one work. Reachability is deliberately
 * out of scope - the page is fetched server-side by the review script.
 */
export function checkVideoUrl(platform: string, rawUrl: string): VideoUrlCheck {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl.trim());
  } catch {
    return { ok: false, issue: "urlInvalid" };
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return { ok: false, issue: "urlInvalid" };
  }
  const rule = VIDEO_URL_RULES[platform as keyof typeof VIDEO_URL_RULES];
  if (!rule) return { ok: true };

  const host = parsed.hostname.toLowerCase();
  // Short-link hosts are matched exactly, before the subdomain-aware allow-list:
  // a subdomain of a share domain is not the platform, and a bare short host
  // carries no id while everything else is the code.
  if (rule.shortHosts?.some((candidate) => host === candidate)) {
    return parsed.pathname.replace(/\/+$/, "").length > 1
      ? { ok: true }
      : { ok: false, issue: "urlMissingId" };
  }
  const matches = (candidate: string) =>
    host === candidate || host.endsWith(`.${candidate}`);
  if (!rule.hosts.some(matches)) {
    return { ok: false, issue: "urlPlatformMismatch" };
  }
  if (!rule.idPatterns.some((pattern) => pattern.test(parsed.pathname))) {
    return { ok: false, issue: "urlMissingId" };
  }
  if (platform === "xiaohongshu") {
    // Anonymous fetches only accept APP-share tokens: a bare /explore/{id}
    // has none, and pc_share tokens are rejected by the risk page.
    const token = parsed.searchParams.get("xsec_token");
    const source = parsed.searchParams.get("xsec_source");
    if (!token || source === "pc_share") {
      return { ok: false, issue: "urlXhsTokenRequired" };
    }
  }
  return { ok: true };
}

/**
 * Platform-side showcase API, reached from the browser with the subdomain's
 * `console_token` cookie - the authentication `./platform.ts` already uses for
 * the Credits endpoints. Deliberately not proxied: in a hosted deployment the
 * Creator backend has no platform identity, so it cannot make this call.
 */
export const PLATFORM_SHOWCASE_VIDEOS_PATH =
  "/api/v1/experience-officer/videos";

/** Paging mirrors the backend proxy, so both transports read the same window. */
const PAGE_SIZE = 100;
const MAX_PAGES = 10;
/** Standard tier: at least one approved video published inside this window. */
const NORMAL_RECENT_DAYS = 14;
/** High-quality tier: an approved, liked video inside this window. */
const HIGH_QUALITY_RECENT_DAYS = 30;
const DAY_MS = 86_400_000;
const VIDEO_URL_LIMIT = 1024;
const REMARK_LIMIT = 2000;

/**
 * A platform failure that keeps both the HTTP status and the platform's own
 * error code, so the store still recognises `DUPLICATE_VIDEO_URL` and the
 * transport fallback can tell "the gateway refused" from "the platform said
 * no". Exported for tests that assert on the fallback decision.
 */
export class PlatformShowcaseError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "PlatformShowcaseError";
    this.status = status;
    this.code = code;
  }
}

/**
 * Same-origin fetch carrying the gateway cookie.
 *
 * `credentials: "include"` is what lets the platform recognise the deployment
 * owner. Creator's bearer is deliberately absent: the platform ignores
 * Authorization on these endpoints, the same as it does for `credits-usage`.
 */
async function platformFetch(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  try {
    return await fetch(path, {
      ...init,
      credentials: "include",
      cache: "no-store",
      headers: {
        Accept: "application/json",
        ...(init.headers as Record<string, string> | undefined),
      },
    });
  } catch (error) {
    throw new PlatformShowcaseError(
      0,
      "NETWORK_ERROR",
      error instanceof Error ? error.message : String(error),
    );
  }
}

/** The documented shape wraps the payload in `data`; tolerate a bare object. */
function unwrapData(payload: unknown): Record<string, unknown> | null {
  const body =
    payload && typeof payload === "object" && "data" in payload
      ? (payload as { data: unknown }).data
      : payload;
  return body && typeof body === "object"
    ? (body as Record<string, unknown>)
    : null;
}

/**
 * Read a platform JSON body, refusing anything else.
 *
 * A subdomain gateway or an SPA catch-all can answer an unrouted path with 200
 * and HTML. Reading that as "this officer has no submissions" would empty the
 * history list, and on a POST it would report a submission the platform never
 * stored - so a non-JSON answer counts as the transport being unavailable and
 * the call falls back to the proxy instead.
 */
async function platformJson(response: Response): Promise<unknown> {
  const contentType = response.headers.get("Content-Type") ?? "";
  if (!contentType.includes("application/json")) {
    throw new PlatformShowcaseError(
      response.status,
      "GATEWAY_NOT_JSON",
      `Platform 响应不是 JSON（${contentType || "无 Content-Type"}）`,
    );
  }
  return response.json().catch(() => null);
}

/** Read the platform's `{ error: { code, message } }` envelope. */
async function platformError(
  response: Response,
): Promise<PlatformShowcaseError> {
  const payload = await response.json().catch(() => null);
  const envelope =
    payload && typeof payload === "object" && "error" in payload
      ? (payload as { error?: Record<string, unknown> }).error
      : undefined;
  const code =
    envelope && typeof envelope.code === "string"
      ? envelope.code
      : `HTTP_${response.status}`;
  const message =
    envelope && typeof envelope.message === "string" && envelope.message
      ? envelope.message
      : `Platform 响应 HTTP ${response.status}`;
  return new PlatformShowcaseError(response.status, code, message);
}

/** A negative, fractional or non-numeric total is ignored, not trusted. */
function coerceTotal(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) {
    return null;
  }
  return Math.floor(value);
}

function asNumber(value: unknown): number {
  const parsed = typeof value === "string" ? Number(value) : value;
  return typeof parsed === "number" && Number.isFinite(parsed) ? parsed : 0;
}

/** Drop a row the UI cannot render rather than let it blank the whole list. */
function normalizeRecord(row: unknown): ShowcaseSubmissionRecord | null {
  if (!row || typeof row !== "object") return null;
  const record = row as Record<string, unknown>;
  if (typeof record.video_url !== "string" || !record.video_url) return null;
  const status = record.review_status;
  const reviewStatus: ReviewStatus =
    status === "passed" || status === "rejected" ? status : "pending";
  return {
    id: String(record.id ?? ""),
    publish_platform: String(record.publish_platform ?? ""),
    publish_platform_label:
      typeof record.publish_platform_label === "string"
        ? record.publish_platform_label
        : undefined,
    video_url: record.video_url,
    remark: typeof record.remark === "string" ? record.remark : undefined,
    review_status: reviewStatus,
    review_status_label:
      typeof record.review_status_label === "string"
        ? record.review_status_label
        : undefined,
    like_count: asNumber(record.like_count),
    is_high_quality: record.is_high_quality === true,
    publish_at:
      typeof record.publish_at === "string" ? record.publish_at : null,
    created_at: typeof record.created_at === "string" ? record.created_at : "",
  };
}

/** The first actual boolean among the candidates; anything else is "unstated". */
function pickBoolean(...values: unknown[]): boolean | null {
  for (const value of values) {
    if (typeof value === "boolean") return value;
  }
  return null;
}

/** A nested object, or an empty one so callers can index it unconditionally. */
function objectAt(source: unknown, key: string): Record<string, unknown> {
  const value =
    source && typeof source === "object"
      ? (source as Record<string, unknown>)[key]
      : undefined;
  return value && typeof value === "object"
    ? (value as Record<string, unknown>)
    : {};
}

/**
 * Officer identity, wherever the platform attaches it.
 *
 * Every experience-officer response carries `is_experience_officer` except the
 * ops write-back, but the envelope does not pin which level holds it, so check
 * the plausible ones in turn: `data`, the envelope top level, `meta`, then the
 * first row. Only a real boolean counts - an absent flag stays null, which reads
 * as "the platform did not say" and never as "not an officer".
 */
function readOfficerFlag(
  payload: unknown,
  body: Record<string, unknown>,
  rows: unknown[],
): boolean | null {
  const envelope =
    payload && typeof payload === "object"
      ? (payload as Record<string, unknown>)
      : {};
  const meta = { ...objectAt(envelope, "meta"), ...objectAt(body, "meta") };
  const [firstRow] = rows;
  return pickBoolean(
    body.is_experience_officer,
    envelope.is_experience_officer,
    meta.is_experience_officer,
    firstRow && typeof firstRow === "object"
      ? (firstRow as Record<string, unknown>).is_experience_officer
      : undefined,
  );
}

/** One paged read: the rows, plus whatever officer identity they report. */
export interface PlatformShowcaseRead {
  items: ShowcaseSubmissionRecord[];
  /** Null when no page carried the flag. */
  isExperienceOfficer: boolean | null;
}

/**
 * Every work this account has submitted, newest first, across pages.
 *
 * `total` is trusted only after a *full* page has arrived, and a short page
 * ends the loop on its own - so a wrong total can never truncate a list that
 * still has rows to give. Running out of pages is a bug or a runaway account,
 * and is reported instead of being passed off as a complete history.
 */
async function readPlatformShowcase(): Promise<PlatformShowcaseRead> {
  const items: ShowcaseSubmissionRecord[] = [];
  let isExperienceOfficer: boolean | null = null;
  let remaining: number | null = null;
  for (let page = 1; page <= MAX_PAGES; page += 1) {
    const response = await platformFetch(
      `${PLATFORM_SHOWCASE_VIDEOS_PATH}?page=${page}&pageSize=${PAGE_SIZE}`,
    );
    if (!response.ok) throw await platformError(response);
    const payload = await platformJson(response);
    const body = unwrapData(payload);
    // An envelope with no `items` is not this API answering; refuse it rather
    // than read it as an empty history.
    if (!body || !Array.isArray(body.items)) {
      throw new PlatformShowcaseError(
        response.status,
        "GATEWAY_NOT_JSON",
        "Platform 响应缺少 items 列表",
      );
    }
    const rows = body.items;
    // The first page that states the identity settles it; later pages repeat it.
    if (isExperienceOfficer === null) {
      isExperienceOfficer = readOfficerFlag(payload, body, rows);
    }
    for (const row of rows) {
      const record = normalizeRecord(row);
      if (record) items.push(record);
    }
    if (rows.length < PAGE_SIZE) break;
    if (remaining === null) remaining = coerceTotal(body?.total);
    if (remaining !== null) {
      remaining -= rows.length;
      if (remaining <= 0) break;
    }
    if (page === MAX_PAGES) {
      console.warn(
        `[qwenpaw-creator] showcase history truncated at ${items.length} items ` +
          `(${MAX_PAGES} pages x ${PAGE_SIZE})`,
      );
    }
  }
  return { items, isExperienceOfficer };
}

/** The rows alone, for callers that only need the history or the URL list. */
export async function fetchPlatformShowcaseItems(): Promise<
  ShowcaseSubmissionRecord[]
> {
  return (await readPlatformShowcase()).items;
}

/**
 * Age of a platform timestamp in milliseconds.
 *
 * The platform sends ISO-8601 *local* time with no offset, which `Date` reads
 * in the browser's own zone - the same reading the proxy gets from
 * `datetime.fromisoformat`. A missing or unparseable timestamp yields null, and
 * callers skip that row instead of counting it as ancient.
 */
function publishedAgeMs(publishAt: string | null): number | null {
  if (!publishAt) return null;
  const parsed = new Date(publishAt).getTime();
  if (Number.isNaN(parsed)) return null;
  return Date.now() - parsed;
}

/**
 * Whether the platform has frozen this work: once the 30-day window passes it
 * stops updating likes, status and publish time, so the row can never (re)enter
 * a counting window. The clock is the publish time, falling back to the submit
 * time while no publish time has been written - a publish-less row that aged
 * past the window is just as frozen. Rejections freeze the same way: past
 * the window the verdict can no longer change, so old rejected rows archive
 * here too and the rejected bucket keeps only recent, still-live ones.
 */
export function isShowcaseExpired(item: ShowcaseSubmissionRecord): boolean {
  const age =
    publishedAgeMs(item.publish_at) ?? publishedAgeMs(item.created_at);
  return age !== null && age > HIGH_QUALITY_RECENT_DAYS * DAY_MS;
}

/** Tier conditions, mirroring the proxy's `_conditions` arithmetic. */
export function computeShowcaseConditions(
  items: ShowcaseSubmissionRecord[],
): ShowcaseConditions {
  let recentPassed = 0;
  let highQuality = false;
  for (const item of items) {
    if (item.review_status !== "passed") continue;
    const age = publishedAgeMs(item.publish_at);
    if (age === null || age < 0) continue;
    if (age <= NORMAL_RECENT_DAYS * DAY_MS) recentPassed += 1;
    if (age <= HIGH_QUALITY_RECENT_DAYS * DAY_MS && item.is_high_quality) {
      highQuality = true;
    }
  }
  return {
    normal: { met: recentPassed >= 1 },
    high_quality: { met: highQuality },
  };
}

/** The summary shape both transports hand the panel. */
export function summarizeShowcaseItems(
  items: ShowcaseSubmissionRecord[],
  isExperienceOfficer: boolean | null = null,
): ShowcaseSummary {
  const conditions = computeShowcaseConditions(items);
  return {
    // Gated exactly as the platform states it: `false` hides the panel, while
    // a missing flag - an older platform build, or the backend proxy, which
    // holds no platform identity - falls back to true so submissions stay
    // open to any signed-in account, per the documented rule.
    is_experience_officer: isExperienceOfficer ?? true,
    conditions,
    speedup: { unlocked: conditions.high_quality.met },
    submissions: items,
  };
}

/**
 * Failure codes meaning the platform never answered, so the proxy is worth
 * trying. Kept apart from the status list: a 200 carrying HTML says nothing
 * useful about the status code.
 */
const TRANSPORT_FAILURE_CODES = new Set(["NETWORK_ERROR", "GATEWAY_NOT_JSON"]);

/**
 * Whether the direct call failed *before* reaching the platform.
 *
 * 404 means the subdomain gateway has no route for the path, 401/403 that it
 * refused the cookie for it, and 0 that the request never completed. Only those
 * justify trying the backend proxy; anything else came from the platform and
 * must surface as-is.
 */
function directTransportUnavailable(error: unknown): boolean {
  if (!(error instanceof PlatformShowcaseError)) return true;
  if (TRANSPORT_FAILURE_CODES.has(error.code)) return true;
  return [0, 401, 403, 404].includes(error.status);
}

/**
 * The dialog already guards these, but the direct transport has no backend in
 * front of it and a rejected submission still costs a rate-limit slot (5 per
 * user per day), so the platform's own limits are enforced here as well.
 */
function validateSubmission(body: ShowcaseSubmission): ShowcaseSubmission {
  const publishPlatform = body.publish_platform.trim();
  const url = body.video_url.trim();
  const remark = (body.remark ?? "").trim();
  const rejected = (message: string) =>
    new CreatorHttpError(400, {
      code: "PLATFORM_SUBMISSION_REJECTED",
      message,
    });
  if (!(SHOWCASE_PLATFORMS as readonly string[]).includes(publishPlatform)) {
    throw rejected("请选择支持的发布平台");
  }
  if (url.length > VIDEO_URL_LIMIT) {
    throw rejected(`视频链接超过 ${VIDEO_URL_LIMIT} 字符`);
  }
  if (!/^https?:\/\//i.test(url)) {
    throw rejected("请填写有效的视频链接");
  }
  if (remark.length > REMARK_LIMIT) {
    throw rejected(`备注超过 ${REMARK_LIMIT} 字符`);
  }
  return {
    publish_platform: publishPlatform,
    video_url: url,
    ...(remark ? { remark } : {}),
  };
}

/** POST one work; resolves to the stored record and the identity reported. */
async function submitToPlatform(payload: ShowcaseSubmission): Promise<{
  record: ShowcaseSubmissionRecord | null;
  isExperienceOfficer: boolean | null;
}> {
  const response = await platformFetch(PLATFORM_SHOWCASE_VIDEOS_PATH, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw await platformError(response);
  const envelope = await platformJson(response);
  const data = unwrapData(envelope);
  return {
    record: normalizeRecord(data),
    isExperienceOfficer: readOfficerFlag(envelope, data ?? {}, []),
  };
}

/**
 * Proxied summaries carry platform rows untouched. Run them through the same
 * shape the direct transport applies, so a row without `id` or `created_at`
 * cannot break the history list (key collisions, Invalid Date).
 */
function normalizeProxiedSummary(proxied: ShowcaseSummary): ShowcaseSummary {
  const rows = Array.isArray(proxied.submissions) ? proxied.submissions : [];
  return {
    ...proxied,
    submissions: rows
      .map(normalizeRecord)
      .filter((item): item is ShowcaseSubmissionRecord => item !== null),
  };
}

/** The panel's whole state: tier conditions, speed-up, and the history. */
export async function fetchShowcaseSummary(): Promise<ShowcaseSummary> {
  try {
    const read = await readPlatformShowcase();
    return summarizeShowcaseItems(read.items, read.isExperienceOfficer);
  } catch (error) {
    if (!directTransportUnavailable(error)) throw error;
    // Off-platform, or a gateway that does not route the path: the self-hosted
    // proxy is the only transport left. Logged because a panel that vanishes
    // without a word is undiagnosable from the UI alone.
    console.warn(
      "[qwenpaw-creator] showcase: direct platform call unavailable, " +
        "falling back to the backend proxy",
      error,
    );
    const proxied = await creatorRequest<ShowcaseSummary>("/showcase/summary");
    return normalizeProxiedSummary(proxied);
  }
}

/**
 * Every link this account has ever submitted, across platforms and pages. The
 * loaded summary can be stale or paged, so the duplicate pre-check asks the
 * source of truth instead of trusting the in-memory list.
 */
export async function fetchSubmittedVideoUrls(): Promise<string[]> {
  try {
    const items = await fetchPlatformShowcaseItems();
    return items.map((item) => item.video_url);
  } catch (error) {
    if (!directTransportUnavailable(error)) throw error;
    return creatorRequest<string[]>("/showcase/submitted-urls");
  }
}

/**
 * Submit one published work.
 *
 * The platform identifies the submitter from the cookie, so the body is exactly
 * the form: platform, link, and an optional note.
 */
export async function submitShowcase(
  body: ShowcaseSubmission,
): Promise<ShowcaseSummary> {
  const payload = validateSubmission(body);
  let accepted = false;
  try {
    const { record, isExperienceOfficer } = await submitToPlatform(payload);
    accepted = true;
    try {
      // A POST answers with the single new record, so re-read the list: the
      // panel and the history dialog then update in one flow.
      const read = await readPlatformShowcase();
      return summarizeShowcaseItems(
        read.items,
        read.isExperienceOfficer ?? isExperienceOfficer,
      );
    } catch {
      // The write landed and only the re-read failed. Showing the record we
      // were handed beats reporting a failure for a submission that succeeded.
      return summarizeShowcaseItems(
        record ? [record] : [],
        isExperienceOfficer,
      );
    }
  } catch (error) {
    // Never replay a write the platform already accepted, and never replay a
    // business rejection: either would burn another rate-limit slot.
    if (accepted || !directTransportUnavailable(error)) throw error;
    const proxied = await creatorRequest<ShowcaseSummary>(
      "/showcase/submissions",
      {
        method: "POST",
        body: jsonBody(payload),
      },
    );
    // The write answers in the same shape as the read, so the rows need the
    // same normalisation or the store's list drops back to raw values.
    return normalizeProxiedSummary(proxied);
  }
}
