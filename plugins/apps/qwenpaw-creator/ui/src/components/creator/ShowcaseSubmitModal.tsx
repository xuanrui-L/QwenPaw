import { useState, type ReactNode } from "react";
import { Button, Input, Modal, Select, message } from "antd";
import { Send, ExternalLink, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useShowcaseStore } from "@/store/showcaseStore";
import {
  checkVideoUrl,
  fetchSubmittedVideoUrls,
  normalizeVideoUrl,
  PLATFORM_LABEL_KEY,
  SHOWCASE_PLATFORMS,
} from "@/api/creator/showcase";

/**
 * "Submit a published video" dialog.
 *
 * The form only asks for what the person actually knows - where they published
 * it, the link, and an optional note. The platform resolves the submitter from
 * the bearer token, so no username/email/account id is displayed or sent.
 */

function Field({
  label,
  required,
  error,
  children,
}: {
  label: string;
  required?: boolean;
  error?: string;
  children: ReactNode;
}) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-xs font-medium text-[var(--color-text-primary)]">
        {label}
        {required && (
          <span className="ml-0.5 text-[var(--color-danger)]">*</span>
        )}
      </span>
      {children}
      {error && (
        <span className="text-xs text-[var(--color-danger)]" role="alert">
          {error}
        </span>
      )}
    </label>
  );
}

export default function ShowcaseSubmitModal({
  onClose,
}: {
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const submit = useShowcaseStore((state) => state.submit);
  const submitting = useShowcaseStore((state) => state.submitting);
  const [platform, setPlatform] = useState("");
  const [videoUrl, setVideoUrl] = useState("");
  const [remark, setRemark] = useState("");
  const [urlError, setUrlError] = useState("");
  const [platformError, setPlatformError] = useState("");
  // True while the duplicate pre-check is querying the submitted links.
  const [checking, setChecking] = useState(false);

  const urlValid = /^https?:\/\/\S+/i.test(videoUrl.trim());

  async function onSubmit() {
    // The button stays enabled for incomplete input: a disabled button gives
    // no reason, and "nothing happens" reads as a broken form.
    if (!platform) {
      setPlatformError(t("showcase.platformRequired"));
      return;
    }
    if (!urlValid) {
      setUrlError(t("showcase.urlInvalid"));
      return;
    }
    if (submitting || checking) return;
    // Format/host check runs here rather than on every keystroke: a link that
    // names another platform or carries no work id never reaches the platform.
    const urlCheck = checkVideoUrl(platform, videoUrl);
    if (!urlCheck.ok) {
      setUrlError(t(`showcase.${urlCheck.issue}`));
      return;
    }
    // Duplicate pre-check against the backend's full history: the loaded
    // summary can be stale or paged, so ask the source of truth. A failed
    // check is not fatal - the submit endpoint keeps the hard guard.
    setChecking(true);
    let alreadySubmitted = false;
    try {
      const urls = await fetchSubmittedVideoUrls();
      const incoming = normalizeVideoUrl(videoUrl);
      alreadySubmitted = urls.some(
        (url) => normalizeVideoUrl(url) === incoming,
      );
    } catch {
      alreadySubmitted = false;
    } finally {
      setChecking(false);
    }
    if (alreadySubmitted) {
      setUrlError(t("showcase.urlDuplicate"));
      return;
    }
    const outcome = await submit({
      publish_platform: platform,
      video_url: videoUrl.trim(),
      remark: remark.trim() || undefined,
    });
    // NOTE: this project builds with strictNullChecks off, where TS skips
    // truthiness narrowing on a discriminated union - compare `ok` to the
    // literal so the failure branch narrows to the `{ reason }` member.
    if (outcome.ok === false) {
      if (outcome.reason === "duplicate") {
        setUrlError(t("showcase.urlDuplicate"));
      } else {
        message.error(outcome.message || t("showcase.submitFailed"));
      }
      return;
    }
    message.success(t("showcase.submitted"));
    onClose();
  }

  return (
    <Modal
      open
      centered
      width={460}
      title={t("showcase.modalTitle")}
      closeIcon={<X size={18} />}
      mask={{ closable: false }}
      keyboard={!submitting}
      onCancel={() => {
        if (!submitting) onClose();
      }}
      footer={
        <div className="flex justify-end gap-2">
          <Button onClick={onClose} disabled={submitting || checking}>
            {t("common.cancel")}
          </Button>
          <Button
            type="primary"
            icon={<Send size={14} />}
            loading={submitting || checking}
            disabled={submitting || checking}
            onClick={() => void onSubmit()}
          >
            {t("showcase.submitAction")}
          </Button>
        </div>
      }
    >
      <p className="mb-3 text-xs text-[var(--color-text-secondary)]">
        {t("showcase.modalIntro")}
      </p>
      <div className="flex flex-col gap-3">
        <Field label={t("showcase.platform")} required error={platformError}>
          <Select
            value={platform || undefined}
            placeholder={t("showcase.platformPlaceholder")}
            status={platformError ? "error" : undefined}
            onChange={(value: string) => {
              setPlatform(value);
              setPlatformError("");
            }}
            options={SHOWCASE_PLATFORMS.map((key) => ({
              value: key,
              label: t(PLATFORM_LABEL_KEY[key]),
            }))}
          />
        </Field>
        <Field label={t("showcase.videoUrl")} required error={urlError}>
          <Input
            value={videoUrl}
            maxLength={1024}
            placeholder={t("showcase.videoUrlPlaceholder")}
            status={urlError ? "error" : undefined}
            onChange={(event) => {
              setVideoUrl(event.target.value);
              setUrlError("");
            }}
          />
        </Field>
        {urlError && urlValid && (
          <a
            href={videoUrl.trim()}
            target="_blank"
            rel="noreferrer noopener"
            className="-mt-1.5 flex w-fit items-center gap-1 text-xs text-[var(--color-accent)] hover:underline"
          >
            {t("showcase.openLinkCheck")}
            <ExternalLink size={12} className="shrink-0 opacity-70" />
          </a>
        )}
        <Field label={`${t("showcase.remark")}（${t("common.optional")}）`}>
          <Input.TextArea
            rows={2}
            value={remark}
            maxLength={2000}
            placeholder={t("showcase.remarkPlaceholder")}
            onChange={(event) => setRemark(event.target.value)}
          />
        </Field>
      </div>
    </Modal>
  );
}
