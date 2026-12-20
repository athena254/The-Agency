/*
  Pure catalogue logic for the Skills page (R11).

  Kept out of the component so the filter, count and selection rules are
  testable without a browser: the page renders exactly what these functions
  return. A row is one registered *version*, never just a skill ID, and the
  loaded list is a bounded window - these helpers never turn it into a total.

  Deliberately import-free: the Playwright spec compiles this file under the
  node/next resolution project too, where extensionless relative imports are
  errors. Callers keep their own richer row type through the generic.
*/

/** The minimum a registry row must expose to be catalogued. */
export interface CatalogueEntry {
  skill_id: string
  version: string
  name: string
  status: string
}

export const ALL_SKILL_STATUSES = 'all'

/** Stable row identity: one registered version, never just the skill ID. */
export function skillKey(skill: Pick<CatalogueEntry, 'skill_id' | 'version'>): string {
  return `${skill.skill_id}@${skill.version}`
}

/** Name or stable ID, case-insensitive; the description stays in the drawer. */
export function matchesSkillTerm(
  skill: Pick<CatalogueEntry, 'name' | 'skill_id'>,
  term: string,
): boolean {
  const needle = term.trim().toLowerCase()
  if (!needle) return true
  return (
    skill.name.toLowerCase().includes(needle) || skill.skill_id.toLowerCase().includes(needle)
  )
}

/** Distinct lifecycle statuses in the loaded window, sorted for a stable bar. */
export function skillStatuses(skills: readonly CatalogueEntry[]): string[] {
  return [...new Set(skills.map((skill) => skill.status))].sort()
}

export interface SkillFilter {
  term: string
  status: string
}

export interface FilteredSkills<T> {
  skills: T[]
  /** The status actually applied: a vanished status falls back to all. */
  status: string
}

export function filterSkills<T extends CatalogueEntry>(
  skills: readonly T[],
  { term, status }: SkillFilter,
): FilteredSkills<T> {
  const statuses = skillStatuses(skills)
  const applied =
    status === ALL_SKILL_STATUSES || statuses.includes(status) ? status : ALL_SKILL_STATUSES
  return {
    status: applied,
    skills: skills.filter(
      (skill) =>
        (applied === ALL_SKILL_STATUSES || skill.status === applied) &&
        matchesSkillTerm(skill, term),
    ),
  }
}

/** Filtered rows against the loaded window - never a global total. */
export function skillCountLabel(shown: number, loaded: number): string {
  if (loaded === 0) return '0 skills'
  if (shown === loaded) return `${loaded} ${loaded === 1 ? 'skill' : 'skills'}`
  return `${shown} of ${loaded} skills`
}
