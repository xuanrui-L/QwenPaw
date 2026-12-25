import { matchSlashCommands } from "./slashCommands";

interface SlashHintProps {
  value: string;
  onSelect: (name: string) => void;
}

/**
 * Tiny "/" autocomplete for Creator-owned commands.
 *
 * Rendered inside the composer's dashed box; the parent must be `relative`
 * so the dropdown can hang below the textarea without clipping.
 */
export default function SlashHint({ value, onSelect }: SlashHintProps) {
  const matches = matchSlashCommands(value);
  if (matches.length === 0) return null;
  return (
    <div
      data-slash-hint
      className="absolute inset-x-3 top-full z-20 mt-1 overflow-hidden rounded-md border border-[var(--color-border)] bg-[var(--color-bg-elevated)] shadow-lg"
    >
      {matches.map((cmd) => (
        <button
          key={cmd.name}
          type="button"
          data-slash-hint-item={cmd.name}
          onClick={() => onSelect(cmd.name)}
          className="flex w-full items-baseline gap-2 px-3 py-2 text-left text-xs hover:bg-[var(--color-bg-secondary)]"
        >
          <span className="shrink-0 font-mono font-medium text-[var(--color-text-primary)]">
            {cmd.name}
          </span>
          <span className="truncate text-[var(--color-text-tertiary)]">
            {cmd.description}
          </span>
        </button>
      ))}
    </div>
  );
}
