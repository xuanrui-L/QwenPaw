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
