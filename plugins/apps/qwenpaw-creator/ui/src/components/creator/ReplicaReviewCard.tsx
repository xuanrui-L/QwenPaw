import { useEffect, useMemo, useState } from "react";
import { Button, Checkbox, Select, message } from "antd";
import { Check, ImagePlus, Users, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  getReplicaBackgroundCandidates,
  selectProjectBackground,
  selectProjectPersons,
} from "@/api/creator/projects";
import {
  getAssetContentUrl,
  ingestAssetFile,
} from "@/api/creator/assets";
import type {
  PersonRecordDocument,
  ProjectDocument,
} from "@/contracts/creator";

/**
 * Replica replacement reviews, pinned in the decision tray. Person mapping
 * and background choice are separate review units: each keeps a local draft
 * and only lands in project settings when its own confirm button is pressed.
 */
export default function ReplicaReviewCard({
  projectId,
  project,
  variant,
}: {
  projectId: string;
  project: ProjectDocument;
  variant: "person" | "background";
}) {
  const { t } = useTranslation();
  const settings = project.settings;
  const versions = useMemo(
    () => Object.values(project.assets.source_versions_by_id),
    [project],
  );
  const images = useMemo(
    () =>
      versions.filter(
        (version) =>
          version.media_kind === "image" &&
          !version.logical_asset_id.startsWith("person-"),
      ),
    [versions],
  );
  const confirmedBg = settings.replica_background ?? null;
  // Same pool the replica pickup uses: uploads minus persons minus background.
  const subjects = useMemo(
    () => images.filter((version) => version.version_id !== confirmedBg),
    [images, confirmedBg],
  );
  const persons: PersonRecordDocument[] = settings.persons ?? [];

  const [personDraft, setPersonDraft] = useState<Record<string, number>>({});
  const [bgDraft, setBgDraft] = useState<string | null>(confirmedBg);
  const [busy, setBusy] = useState(false);
  const [understoodScenes, setUnderstoodScenes] = useState<string[]>([]);
  // Scene candidates from source understanding (scene-kind, no character).
  useEffect(() => {
    let cancelled = false;
    void getReplicaBackgroundCandidates(projectId)
      .then((result) => {
        if (!cancelled) setUnderstoodScenes(result.versionIds ?? []);
      })
      .catch(() => {
        if (!cancelled) setUnderstoodScenes([]);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, settings.replica_scene_versions?.join(",")]);
  // Scene images only: uploads that were explicitly used as a background, or
  // that source understanding judged to be a scene. Character/subject images
  // must never surface in the background picker, otherwise a click silently
  // steals them out of the subject pool.
  const sceneImages = useMemo(() => {
    const sceneIds = new Set<string>([
      ...understoodScenes,
      ...(settings.replica_scene_versions ?? []),
      ...(confirmedBg ? [confirmedBg] : []),
      ...(bgDraft ? [bgDraft] : []),
    ]);
    return images.filter((version) => sceneIds.has(version.version_id));
  }, [
    images,
    understoodScenes,
    settings.replica_scene_versions,
    confirmedBg,
    bgDraft,
  ]);

  useEffect(() => {
    const map: Record<string, number> = {};
    for (const target of settings.replica_targets ?? []) {
      map[target.person_version_id] = target.subject_index;
    }
    setPersonDraft(map);
  }, [settings.replica_targets]);
  useEffect(() => {
    setBgDraft(settings.replica_background ?? null);
  }, [settings.replica_background]);

  const confirmedMap = useMemo(() => {
    const map: Record<string, number> = {};
    for (const target of settings.replica_targets ?? []) {
      map[target.person_version_id] = target.subject_index;
    }
    return map;
  }, [settings.replica_targets]);
  const personDirty =
    JSON.stringify(personDraft) !== JSON.stringify(confirmedMap);
  const bgDirty = bgDraft !== confirmedBg;

  const confirmPersons = async () => {
    setBusy(true);
    try {
      await selectProjectPersons(
        projectId,
        Object.entries(personDraft).map(([personId, subjectIndex]) => ({
          personId,
          subjectIndex,
        })),
      );
      message.success(t("persons.confirmed"));
    } catch (error) {
      message.error((error as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const confirmBackground = async () => {
    setBusy(true);
    try {
      await selectProjectBackground(projectId, bgDraft);
      message.success(t("persons.confirmed"));
    } catch (error) {
      message.error((error as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const pickBackground = (versionId: string) => {
    setBgDraft(versionId);
  };


  const header = (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
      {variant === "person" ? (
        <Users className="h-3.5 w-3.5 shrink-0 text-[var(--color-accent)]" />
      ) : (
        <ImagePlus className="h-3.5 w-3.5 shrink-0 text-[var(--color-accent)]" />
      )}
      <h3 className="min-w-0 truncate text-xs font-semibold text-[var(--color-text-primary)]">
        {variant === "person"
          ? t("persons.reviewPerson")
          : t("persons.reviewBackground")}
      </h3>
      {(variant === "person" ? personDirty : bgDirty) && (
        <span className="shrink-0 whitespace-nowrap rounded-full bg-[var(--color-accent-soft)] px-1.5 py-0.5 text-[11px] text-[var(--color-accent)]">
          {t("persons.unconfirmed")}
        </span>
      )}
    </div>
  );

  if (variant === "background") {
    return (
      <section className="mb-3 rounded-xl border border-[var(--color-accent)]/35 bg-[var(--color-bg-primary)]/70 p-2.5">
        {header}
        <p className="mt-1 text-[11px] text-[var(--color-text-tertiary)]">
          {t("persons.backgroundHint")}
        </p>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          {sceneImages.map((version) => (
            <button
              key={version.version_id}
              type="button"
              title={version.name}
              onClick={() => pickBackground(version.version_id)}
              className={`relative rounded-md border p-0.5 ${
                bgDraft === version.version_id
                  ? "border-[var(--color-accent)] ring-1 ring-[var(--color-accent)]"
                  : "border-[var(--color-border)]"
              }`}
            >
              <img
                src={getAssetContentUrl(
                  projectId,
                  version.logical_asset_id,
                  version.version_id,
                )}
                alt={version.name}
                className="h-12 w-12 rounded object-cover"
              />
            </button>
          ))}
          <Button
            size="small"
            icon={<ImagePlus size={12} />}
            disabled={busy}
            onClick={() => {
              const input = document.createElement("input");
              input.type = "file";
              input.accept = "image/*";
              input.onchange = () => {
                const file = input.files?.[0];
                if (!file) return;
                setBusy(true);
                void ingestAssetFile(projectId, file, "ATTACH_SOURCE", {
                  notifyAgent: false,
                })
                  .then((asset) => {
                    setBgDraft(asset.assetVersionId);
                    return selectProjectBackground(
                      projectId,
                      asset.assetVersionId,
                    );
                  })
                  .catch((error) => message.error((error as Error).message))
                  .finally(() => setBusy(false));
              };
              input.click();
            }}
          >
            {t("persons.uploadBackground")}
          </Button>
          {(bgDraft || confirmedBg) && (
            <Button
              size="small"
              icon={<X size={12} />}
              disabled={busy}
              onClick={() => {
                setBusy(true);
                void selectProjectBackground(projectId, null)
                  .then(() => {
                    setBgDraft(null);
                    message.success(t("persons.confirmed"));
                  })
                  .catch((error) => message.error((error as Error).message))
                  .finally(() => setBusy(false));
              }}
            >
              {t("persons.cancelBackground")}
            </Button>
          )}
          <Button
            size="small"
            type="primary"
            icon={<Check size={12} />}
            loading={busy}
            disabled={!bgDirty}
            onClick={() => void confirmBackground()}
            className="ml-auto"
          >
            {t("persons.confirmBackground")}
          </Button>
        </div>
        {sceneImages.length === 0 && (
          <p className="mt-2 text-[11px] text-[var(--color-text-tertiary)]">
            {t("persons.none")}
          </p>
        )}
      </section>
    );
  }

  return (
    <section className="mb-3 rounded-xl border border-[var(--color-accent)]/35 bg-[var(--color-bg-primary)]/70 p-2.5">
      {header}
      {persons.length === 0 ? (
        <p className="mt-2 text-[11px] text-[var(--color-text-tertiary)]">
          {t("persons.noPersons")}
        </p>
      ) : (
        <>
          <div className="mt-2 grid grid-cols-1 gap-2 lg:grid-cols-2">
            {persons.map((person) => {
              const checked = person.version_id in personDraft;
              return (
                <div
                  key={person.version_id}
                  className={`flex items-center gap-2 rounded-lg border p-2 ${
                    checked
                      ? "border-[var(--color-accent)]/60 bg-[var(--color-accent-soft)]/40"
                      : "border-[var(--color-border)]"
                  }`}
                >
                  <Checkbox
                    checked={checked}
                    disabled={busy || subjects.length === 0}
                    onChange={(event) =>
                      setPersonDraft((prev) => {
                        const next = { ...prev };
                        if (event.target.checked) next[person.version_id] = 0;
                        else delete next[person.version_id];
                        return next;
                      })
                    }
                  />
                  <img
                    src={getAssetContentUrl(
                      projectId,
                      person.person_id,
                      person.version_id,
                    )}
                    alt={person.description}
                    className="h-14 w-10 shrink-0 rounded object-cover"
                  />
                  <div className="min-w-0 flex-1">
                    <p
                      className="line-clamp-2 break-words text-[11px] leading-4 text-[var(--color-text-secondary)]"
                      title={person.description}
                    >
                      {person.description}
                    </p>
                    {checked && (
                      <Select
                        size="small"
                        className="mt-1 w-full"
                        popupMatchSelectWidth={false}
                        labelRender={(option) => (
                          <span title={String(option?.label ?? "")}>
                            {option?.label}
                          </span>
                        )}
                        value={personDraft[person.version_id]}
                        disabled={busy}
                        onChange={(value) =>
                          setPersonDraft((prev) => ({
                            ...prev,
                            [person.version_id]: value,
                          }))
                        }
                        options={subjects.map((subject, index) => ({
                          value: index,
                          label: t("persons.replaceWithShort", {
                            ordinal: index + 1,
                            name: subject.name,
                          }),
                        }))}
                      />
                    )}
                  </div>
                </div>
              );
            })}
          </div>
          {subjects.length === 0 && (
            <p className="mt-1 text-[11px] text-[var(--color-warning)]">
              {t("persons.selectPersonFirst")}
            </p>
          )}
          <div className="mt-2 flex justify-end">
            <Button
              size="small"
              type="primary"
              icon={<Check size={12} />}
              loading={busy}
              disabled={!personDirty}
              onClick={() => void confirmPersons()}
            >
              {t("persons.confirmPersons")}
            </Button>
          </div>
        </>
      )}
    </section>
  );
}