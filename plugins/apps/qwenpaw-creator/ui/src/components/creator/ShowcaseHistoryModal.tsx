import { useState } from "react";
import { Modal, Tag } from "antd";
import { ChevronRight, ExternalLink, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  DAY_MS,
  PLATFORM_LABEL_KEY,
  reviewDisplayOf,
  type ReviewDisplay,
  type ShowcaseSubmissionRecord,
} from "@/api/creator/showcase";

/**
 * Badge text (i18n key) + antd Tag color per review state. Both "passed" states
 * are green (a pass is a pass); rejected is red, under-review is blue, and the
 * frozen expired bucket stays grey - it is an archive, not an outcome.
 */
const REVIEW_BADGE: Record<ReviewDisplay, { labelKey: string; color: string }> =
  {
    passed_normal: {
      labelKey: "showcase.reviewPassedNormal",
      color: "success",
    },
    passed_high_quality: {
      labelKey: "showcase.reviewPassedHighQuality",
      color: "success",
    },
    rejected: { labelKey: "showcase.reviewRejected", color: "error" },
    pending: { labelKey: "showcase.reviewPending", color: "processing" },
    expired: { labelKey: "showcase.reviewExpired", color: "default" },
  };

/**
 * Group display order: actionable buckets first (passed, under-review,
 * rejected), the frozen expired archive last.
 */
const REVIEW_ORDER: ReviewDisplay[] = [
  "passed_high_quality",
  "passed_normal",
  "pending",
  "rejected",
  "expired",
];

/** One submitted link inside a status group. */
function SubmissionItem({ item }: { item: ShowcaseSubmissionRecord }) {
  const { t } = useTranslation();
  const label = PLATFORM_LABEL_KEY[item.publish_platform]
    ? t(PLATFORM_LABEL_KEY[item.publish_platform])
    : item.publish_platform_label ?? item.publish_platform;
  const date = new Date(item.created_at).toLocaleDateString();
  // The 14/30-day windows count from the publish time, so name both
  // dates: an unlabeled date here read as "still inside the window"
  // for a video whose publish time had already aged out. Null until
  // the review script writes it back.
  const publishedAt =
    item.publish_at && !Number.isNaN(new Date(item.publish_at).getTime())
      ? new Date(item.publish_at)
      : null;
  const daysAgo =
    publishedAt === null
      ? null
      : Math.floor((Date.now() - publishedAt.getTime()) / DAY_MS);
  const publishText =
    publishedAt === null
      ? t("showcase.publishAtPending")
      : daysAgo !== null && daysAgo >= 1
      ? t("showcase.publishedAtWithAge", {
          date: publishedAt.toLocaleDateString(),
          n: daysAgo,
        })
      : t("showcase.publishedAt", {
          date: publishedAt.toLocaleDateString(),
        });
  return (
    <li className="flex flex-col gap-1 rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] p-2.5">
      <div className="flex items-center gap-1.5">
        <span className="truncate text-xs font-semibold text-[var(--color-text-primary)]">
          {label}
        </span>
        <span className="ml-auto shrink-0 text-[11px] text-[var(--color-text-secondary)]">
          {t("showcase.submittedAt", { date })}
        </span>
      </div>
      <a
        href={item.video_url}
        target="_blank"
        rel="noreferrer noopener"
        className="flex items-center gap-1 text-xs text-[var(--color-accent)] hover:underline"
      >
        <span className="truncate">{item.video_url}</span>
        <ExternalLink size={12} className="shrink-0 opacity-70" />
      </a>
      <span className="text-[11px] text-[var(--color-text-secondary)]">
        {publishText}
      </span>
      {item.remark && (
        <span className="truncate text-[11px] text-[var(--color-text-secondary)]">
          {item.remark}
        </span>
      )}
    </li>
  );
}

/** A collapsible bucket of submissions sharing one review status. */
function StatusGroup({
  status,
  items,
}: {
  status: ReviewDisplay;
  items: ShowcaseSubmissionRecord[];
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(true);
  const badge = REVIEW_BADGE[status];
  return (
    <div className="flex flex-col gap-1.5">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-1.5 rounded-md px-0.5 py-0.5 text-left transition-colors hover:bg-[var(--color-bg-secondary)]"
      >
        <ChevronRight
          size={14}
          className={`shrink-0 text-[var(--color-text-tertiary)] transition-transform ${
            open ? "rotate-90" : ""
          }`}
        />
        <Tag color={badge.color} style={{ margin: 0 }}>
          {t(badge.labelKey)}
        </Tag>
        <span className="ml-auto shrink-0 text-[11px] tabular-nums text-[var(--color-text-secondary)]">
          {items.length}
        </span>
      </button>
      {status === "rejected" && (
        <p className="pl-6 pr-1 text-[11px] leading-snug text-[var(--color-danger)]">
          {t("showcase.reviewRejectedReason")}
        </p>
      )}
      {status === "expired" && (
        <p className="pl-6 pr-1 text-[11px] leading-snug text-[var(--color-text-tertiary)]">
          {t("showcase.reviewExpiredReason")}
        </p>
      )}
      {open && (
        <ul className="flex flex-col gap-2 pl-1">
          {items.map((item) => (
            <SubmissionItem key={item.id} item={item} />
          ))}
        </ul>
      )}
    </div>
  );
}

/**
 * "View submitted works" dialog.
 *
 * Buckets the officer's submissions by review status (passed high-quality /
 * passed standard / under review / rejected / expired - a work whose 30-day
 * window passed, by publish time or by submit time when that is missing, which
 * the platform froze), each bucket a collapsible group with a colored status
 * tag and a count. Inside a group every entry keeps its
 * platform, submit date, publish date (the one the 14/30-day windows count
 * from, "pending write-back" until the review script sets it), and link
 * (opens the source page in a new tab); a rejected entry also spells out
 * why. A note above the list pins the window to the publish time. Empty
 * buckets are hidden.
 */
export default function ShowcaseHistoryModal({
  submissions,
  onClose,
}: {
  submissions: ShowcaseSubmissionRecord[];
  onClose: () => void;
}) {
  const { t } = useTranslation();
  // Group by status in a fixed order, keeping each bucket newest-first (the
  // incoming list is already newest-first, and filter preserves that order).
  const groups = REVIEW_ORDER.map((status) => ({
    status,
    items: submissions.filter((item) => reviewDisplayOf(item) === status),
  })).filter((group) => group.items.length > 0);

  return (
    <Modal
      open
      centered
      width={520}
      footer={null}
      title={t("showcase.historyTitleWithCount", { count: submissions.length })}
      closeIcon={<X size={18} />}
      onCancel={onClose}
    >
      {submissions.length === 0 ? (
        <div className="py-10 text-center text-sm text-[var(--color-text-secondary)]">
          {t("showcase.historyEmpty")}
        </div>
      ) : (
        <>
          <p className="mb-2 text-[11px] leading-snug text-[var(--color-text-tertiary)]">
            {t("showcase.historyWindowNote")}
          </p>
          <div className="flex max-h-[52vh] flex-col gap-3 overflow-y-auto pr-1">
            {groups.map((group) => (
              <StatusGroup
                key={group.status}
                status={group.status}
                items={group.items}
              />
            ))}
          </div>
        </>
      )}
    </Modal>
  );
}
