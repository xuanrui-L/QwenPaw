import { useState } from "react";
import { Modal, Tag } from "antd";
import { ChevronRight, ExternalLink, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  PLATFORM_LABEL_KEY,
  reviewDisplayOf,
  type ReviewDisplay,
  type ShowcaseSubmissionRecord,
} from "@/api/creator/showcase";

/**
 * Badge text (i18n key) + antd Tag color per review state. Both "passed" states
 * are green (a pass is a pass); rejected is red, under-review is blue.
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
  };

/** Group display order: passed first, then under-review, then rejected. */
const REVIEW_ORDER: ReviewDisplay[] = [
  "passed_high_quality",
  "passed_normal",
  "pending",
  "rejected",
];

/** One submitted link inside a status group; a rejected entry shows its reason. */
function SubmissionItem({ item }: { item: ShowcaseSubmissionRecord }) {
  const { t } = useTranslation();
  const label = PLATFORM_LABEL_KEY[item.publish_platform]
    ? t(PLATFORM_LABEL_KEY[item.publish_platform])
    : item.publish_platform_label ?? item.publish_platform;
  const date = new Date(item.created_at).toLocaleDateString();
  return (
    <li className="flex flex-col gap-1 rounded-md border border-[var(--color-border)] bg-[var(--color-bg-secondary)] p-2.5">
      <div className="flex items-center gap-1.5">
        <span className="truncate text-xs font-semibold text-[var(--color-text-primary)]">
          {label}
        </span>
        <span className="ml-auto shrink-0 text-[11px] text-[var(--color-text-secondary)]">
          {date}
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
      {item.review_status === "rejected" && (
        <span className="text-[11px] text-[var(--color-danger)]">
          {t("showcase.reviewRejectedReason")}
        </span>
      )}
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
 * passed standard / under review / rejected), each bucket a collapsible group
 * with a colored status tag and a count. Inside a group every entry keeps its
 * platform, submit date, and link (opens the source page in a new tab); a
 * rejected entry also spells out why. Empty buckets are hidden.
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
        <div className="flex max-h-[52vh] flex-col gap-3 overflow-y-auto pr-1">
          {groups.map((group) => (
            <StatusGroup
              key={group.status}
              status={group.status}
              items={group.items}
            />
          ))}
        </div>
      )}
    </Modal>
  );
}
