import type { ProjectSummary } from "@/contracts/creator";

const CACHE_VERSION = 1;
const STORAGE_PREFIX = "creator.home.projects";

interface CachedProjectList {
  version: number;
  savedAt: number;
  items: ProjectSummary[];
}

function cacheKey(sortBy: string, sortOrder: string): string {
  return `${STORAGE_PREFIX}.v${CACHE_VERSION}.${sortBy}.${sortOrder}`;
}

export function readHomeProjectsCache(
  sortBy: string,
  sortOrder: string,
): ProjectSummary[] | null {
  try {
    const raw = window.localStorage.getItem(cacheKey(sortBy, sortOrder));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<CachedProjectList>;
    if (parsed.version !== CACHE_VERSION || !Array.isArray(parsed.items)) {
      return null;
    }
    return parsed.items as ProjectSummary[];
  } catch {
    return null;
  }
}

export function writeHomeProjectsCache(
  sortBy: string,
  sortOrder: string,
  items: ProjectSummary[],
): void {
  try {
    const payload: CachedProjectList = {
      version: CACHE_VERSION,
      savedAt: Date.now(),
      items,
    };
    window.localStorage.setItem(
      cacheKey(sortBy, sortOrder),
      JSON.stringify(payload),
    );
  } catch {
    return;
  }
}
