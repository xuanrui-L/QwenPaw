export interface CreatorSlashCommand {
  name: string;
  descKey: string;
}

/**
 * Commands the Creator composer understands natively.
 *
 * These are not host slash commands: the text is sent verbatim into the
 * project conversation and the main agent follows the matching skill. The
 * menu only exists so the entry point is discoverable.
 */
export const CREATOR_SLASH_COMMANDS: CreatorSlashCommand[] = [
  { name: "/hot-clone", descKey: "slash.hotCloneDesc" },
];

/** Match while the user is still typing the command token itself. */
export function matchSlashCommands(text: string): CreatorSlashCommand[] {
  if (!text.startsWith("/")) return [];
  if (/\s/.test(text)) return [];
  const token = text.toLowerCase();
  return CREATOR_SLASH_COMMANDS.filter((cmd) => cmd.name.startsWith(token));
}

/** The skill each command needs in order to actually run. */
export const COMMAND_SKILL_NAMES: Record<string, string> = {
  "/hot-clone": "creator-template-factory",
};

export type CreatorSkillState = "ready" | "missing" | "disabled" | "unknown";

/** Derive a command's install state from the skill list response. */
export function skillStateFor(
  items: { name: string; enabled: boolean }[] | null,
  command: string,
): CreatorSkillState {
  if (!items) return "unknown";
  const required = COMMAND_SKILL_NAMES[command];
  if (!required) return "ready";
  const hit = items.find((item) => item.name === required);
  if (!hit) return "missing";
  return hit.enabled ? "ready" : "disabled";
}

export const SKILL_STATE_KEYS: Record<CreatorSkillState, string> = {
  ready: "",
  unknown: "",
  missing: "slash.stateMissing",
  disabled: "slash.stateDisabled",
};
