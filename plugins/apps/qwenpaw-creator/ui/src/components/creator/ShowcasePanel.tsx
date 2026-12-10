import { useEffect, useRef, useState } from "react";
import { Button } from "antd";
import { Check, History, Sparkles, Upload, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useShowcaseStore } from "@/store/showcaseStore";
import ShowcaseHistoryModal from "./ShowcaseHistoryModal";
import ShowcaseSubmitModal from "./ShowcaseSubmitModal";

/**
 * Experience-officer published-works panel.
 *
 * Rendered inside the Credits ring popover, directly below the balance detail:
 * two condition rows (standard / high-quality videos) that read met / not-met,
 * a "submit a video" button, and the video-model speed-up unlock card. The
 * officer identity rides the showcase read itself (`data.is_experience_officer`
 * on GET /api/v1/experience-officer/videos): only an explicit false hides the
 * panel - a missing flag stays visible, because submissions never required
 * officer status.
 */

function ConditionRow({
  label,
  desc,
  met,
}: {
  label: string;
  desc: string;
  met: boolean;
}) {
  const { t } = useTranslation();
  return (
    <div className="flex items-start justify-between gap-3">
      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="truncate text-xs font-medium text-[var(--color-text-primary)]">
          {label}
        </span>
        <span className="text-[11px] leading-snug text-[var(--color-text-secondary)]">
          {desc}
        </span>
      </div>
      {met ? (
        <span className="flex shrink-0 items-center gap-0.5 text-[11px] font-semibold text-[var(--color-success)]">
          <Check size={12} />
          {t("showcase.conditionMet")}
        </span>
      ) : (
        <span className="flex shrink-0 items-center gap-0.5 text-[11px] text-[var(--color-text-tertiary)]">
          <X size={12} />
          {t("showcase.conditionUnmet")}
        </span>
      )}
    </div>
  );
}

export default function ShowcasePanel() {
  const { t } = useTranslation();
  const status = useShowcaseStore((state) => state.status);
  const summary = useShowcaseStore((state) => state.summary);
  const load = useShowcaseStore((state) => state.load);
  const refresh = useShowcaseStore((state) => state.refresh);
  const [modalOpen, setModalOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const retries = useRef(0);

  useEffect(() => {
    void load();
  }, [load]);

  // A failed read used to blank the panel for the rest of the session: the
  // store outlives the popover and `load` short-circuits once ready, so it
  // never ran again. Retry a few times on its own so a transient platform or
  // network hiccup heals without a page reload; a persistent failure still
  // stays hidden, which is the intended behaviour.
  useEffect(() => {
    // Only a successful read proves the failure is gone. `loading` must keep
    // the count: an error -> loading -> error cycle would otherwise reset the
    // budget every round and a persistent failure would retry forever.
    if (status === "ready") {
      retries.current = 0;
      return;
    }
    if (status !== "error") return;
    if (retries.current >= 3) return;
    const timer = window.setTimeout(() => {
      retries.current += 1;
      void load();
    }, 4000);
    return () => window.clearTimeout(timer);
  }, [status, load]);

  if (status !== "ready" || !summary) return null;
  // The platform's own read decides visibility: false hides the panel, while
  // a missing flag (older platform builds, or the backend proxy that holds no
  // platform identity) stays visible - submissions never required officer
  // status, which is the documented rule.
  if (summary.is_experience_officer === false) return null;

  const { conditions, speedup, submissions } = summary;
  const stateLabel = speedup.unlocked
    ? t("showcase.speedupUnlocked")
    : t("showcase.speedupLocked");

  return (
    <>
      <div
        data-showcase-panel
        className="mt-1.5 flex w-[236px] flex-col gap-2 border-t border-[var(--color-border)] pt-2"
      >
        <div className="text-xs font-semibold text-[var(--color-text-primary)]">
          {t("showcase.title")}
        </div>

        <ConditionRow
          label={t("showcase.normal")}
          desc={t("showcase.conditionNormalDesc")}
          met={conditions.normal.met}
        />
        <ConditionRow
          label={t("showcase.highQuality")}
          desc={t("showcase.conditionHighQualityDesc")}
          met={conditions.high_quality.met}
        />

        <Button
          size="small"
          block
          icon={<Upload size={13} />}
          onClick={() => setModalOpen(true)}
        >
          {t("showcase.submit")}
        </Button>

        <Button
          type="link"
          size="small"
          block
          icon={<History size={13} />}
          onClick={() => {
            // Open on the cached list first, then re-read in the background:
            // the dialog renders immediately and picks up review write-backs
            // that landed after the panel mounted, without a loading flash.
            setHistoryOpen(true);
            void refresh();
          }}
        >
          {t("showcase.viewSubmitted", { n: submissions.length })}
        </Button>

        <div className="flex flex-col gap-1.5 rounded-md bg-[var(--color-bg-secondary)] p-2">
          <div className="flex items-center gap-1 text-xs font-medium text-[var(--color-text-primary)]">
            <Sparkles
              size={13}
              className="shrink-0 text-[var(--color-warning)]"
            />
            <span className="truncate">{t("showcase.speedupTitle")}</span>
            <span className="ml-auto shrink-0 text-[11px] font-normal text-[var(--color-text-secondary)]">
              {stateLabel}
            </span>
          </div>
          <div className="text-[11px] leading-snug text-[var(--color-text-secondary)]">
            {t("showcase.speedupBenefit")}
          </div>
          {speedup.unlocked ? (
            <div className="flex items-center gap-1 text-[11px] text-[var(--color-success)]">
              <Check size={12} />
              {t("showcase.speedupUnlocked")}
            </div>
          ) : (
            <div className="text-[11px] leading-snug text-[var(--color-text-secondary)]">
              {t("showcase.speedupLockedHint")}
            </div>
          )}
        </div>
      </div>

      {modalOpen && <ShowcaseSubmitModal onClose={() => setModalOpen(false)} />}

      {historyOpen && (
        <ShowcaseHistoryModal
          submissions={submissions}
          onClose={() => setHistoryOpen(false)}
        />
      )}
    </>
  );
}
