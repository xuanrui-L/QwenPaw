import { useTranslation } from "react-i18next";
import {
  matchSlashCommands,
  SKILL_STATE_KEYS,
  skillStateFor,
  type CreatorSkillState,
} from "./slashCommands";

interface SlashHintProps {
  value: string;
  onSelect: (name: string) => void;
  /** Skill list items; null while loading or when the fetch failed. */
  skills: { name: string; enabled: boolean }[] | null;
}

/**
 * Tiny "/" autocomplete for Creator-owned commands.
 *
 * Rendered inside the composer's dashed box; the parent must be `relative`
 * so the dropdown can hang below the textarea without clipping. A command
 * whose skill is not installed (or is disabled) shows greyed with the reason
 * instead of pretending it can run.
 */
export default function SlashHint({ value, onSelect, skills }: SlashHintProps) {
  const { t } = useTranslation();
  const matches = matchSlashCommands(value);
  if (matches.length === 0) return null;
  return (
    <div
      data-slash-hint
      className="absolute inset-x-3 top-full z-20 mt-1 overflow-hidden rounded-md border border-[var(--color-border)] bg-[var(--color-bg-elevated)] shadow-lg"
    >
      {matches.map((cmd) => {
        const state: CreatorSkillState = skillStateFor(skills, cmd.name);
        const blocked = state === "missing" || state === "disabled";
        return (
          <button
            key={cmd.name}
            type="button"
            data-slash-hint-item={cmd.name}
            data-slash-hint-state={state}
            disabled={blocked}
            onClick={() => onSelect(cmd.name)}
            className={`flex w-full items-baseline gap-2 px-3 py-2 text-left text-xs ${
              blocked
                ? "cursor-not-allowed opacity-60"
                : "hover:bg-[var(--color-bg-secondary)]"
            }`}
          >
            <span
              className={`shrink-0 font-mono font-medium ${
                blocked
                  ? "text-[var(--color-text-tertiary)]"
                  : "text-[var(--color-text-primary)]"
              }`}
            >
              {cmd.name}
            </span>
            <span className="truncate text-[var(--color-text-tertiary)]">
              {blocked ? t(SKILL_STATE_KEYS[state]) : t(cmd.descKey)}
            </span>
          </button>
        );
      })}
    </div>
  );
}
