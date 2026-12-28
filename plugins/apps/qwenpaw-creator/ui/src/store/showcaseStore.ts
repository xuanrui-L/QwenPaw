import { create } from "zustand";
import {
  DUPLICATE_VIDEO_URL,
  fetchShowcaseSummary,
  submitShowcase,
  type ShowcaseSubmission,
  type ShowcaseSummary,
} from "@/api/creator/showcase";

/**
 * Experience-officer showcase state for the Credits popover.
 *
 * Mirrors `creditsStore`'s resilience contract: this is chrome sitting beside
 * the Credits ring, so a failed load must never throw to the component or
 * blank the rest of the popover - it settles to `error` and the panel renders
 * nothing. Visibility is not decided here: the panel hides only when the
 * showcase read reports the account is not an officer.
 */

export type ShowcaseStatus = "idle" | "loading" | "ready" | "error";

/**
 * Submit result. `duplicate` means the same (platform, link) pair was already
 * submitted (surfaced inline on the URL field); `error` is any other failure.
 */
export type SubmitOutcome =
  | { ok: true }
  | { ok: false; reason: "duplicate" | "error"; message?: string };

interface ShowcaseState {
  status: ShowcaseStatus;
  summary: ShowcaseSummary | null;
  submitting: boolean;
  /** Background re-read in flight; never flips `status` off `ready`. */
  refreshing: boolean;
  load: () => Promise<void>;
  /** Submit one published work; distinguishes a duplicate link from failure. */
  submit: (body: ShowcaseSubmission) => Promise<SubmitOutcome>;
  /**
   * Re-read the summary without blanking the panel.
   *
   * `load` short-circuits once `ready`, and the store outlives the popover, so
   * the history dialog would otherwise keep showing the snapshot taken when
   * the panel first mounted: review write-backs (`pending` to `passed`, like
   * counts, the speed-up unlock) would not surface until a full page reload.
   * This must not reuse `load` - dropping `status` back to `loading` makes the
   * panel return null and takes an open dialog down with it.
   */
  refresh: () => Promise<void>;
}

let inflight: Promise<void> | null = null;

export const useShowcaseStore = create<ShowcaseState>((set, get) => ({
  status: "idle",
  summary: null,
  submitting: false,
  refreshing: false,

  load: async () => {
    if (get().status === "loading") return inflight ?? undefined;
    if (get().status === "ready") return undefined;
    set({ status: "loading" });
    inflight = (async () => {
      try {
        const summary = await fetchShowcaseSummary();
        set({ status: "ready", summary });
      } catch {
        // Off-platform or non-officer: stay silent, the panel hides itself.
        set({ status: "error", summary: null });
      } finally {
        inflight = null;
      }
    })();
    return inflight;
  },

  refresh: async () => {
    if (get().refreshing) return;
    set({ refreshing: true });
    try {
      const summary = await fetchShowcaseSummary();
      set({ summary, status: "ready" });
    } catch {
      // Keep the last good summary on screen: a stale list the officer can
      // still read beats a blank panel that hides every prior submission.
    } finally {
      set({ refreshing: false });
    }
  },

  submit: async (body) => {
    set({ submitting: true });
    try {
      const summary = await submitShowcase(body);
      set({ summary, status: "ready" });
      return { ok: true };
    } catch (error) {
      const httpError = error as {
        code?: string;
        userMessage?: string;
        message?: string;
      } | null;
      const reason =
        httpError?.code === DUPLICATE_VIDEO_URL ? "duplicate" : "error";
      // Platform rule text (e.g. "no bound email") beats the generic toast.
      // Direct platform calls throw PlatformShowcaseError, which keeps the
      // envelope message on `message`; CreatorHttpError exposes it as
      // `userMessage`. Plain transport errors carry neither a code nor text
      // worth showing, so those keep the i18n fallback.
      const message =
        httpError?.userMessage ||
        (httpError?.code ? httpError.message : undefined);
      return { ok: false, reason, message };
    } finally {
      set({ submitting: false });
    }
  },
}));
