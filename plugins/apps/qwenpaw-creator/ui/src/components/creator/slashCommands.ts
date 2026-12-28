export interface CreatorSlashCommand {
  name: string;
  description: string;
}

/**
 * Commands the Creator composer understands natively.
 *
 * These are not host slash commands: the text is sent verbatim into the
 * project conversation and the main agent follows the matching skill. The
 * menu only exists so the entry point is discoverable.
 */
export const CREATOR_SLASH_COMMANDS: CreatorSlashCommand[] = [
  {
    name: "/hot-clone",
    description: "追踪热点视频→配方→本项目内出片，每步需你确认",
  },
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

export const SKILL_STATE_HINTS: Record<CreatorSkillState, string> = {
  ready: "",
  unknown: "",
  missing: "未安装：技能面板导入 creator-template-factory（zip 含 scripts/）",
  disabled: "已禁用：在技能面板启用后使用",
};
