/**
 * The two automatic environment decisions of the EnvSwitcher, kept pure so they
 * can be tested.
 *
 * `envs` is every environment the API offers (it adds the canonical dev/staging/
 * prod a project may not declare); `declared` is what the project's ducta.yaml
 * declares, or null when the API did not say.
 */

/** The environment a first visit starts in: the latest run's, if the project declares it. */
export function initialEnv(latest: string | undefined, envs: string[], declared: string[] | null): string | null {
  if (!latest) return null;
  if (latest === "base") return latest;
  // An undeclared environment runs with the base settings: a first visit that
  // landed there showed "Run staging" as the main action of a project with no staging.
  const usable = declared ?? envs;
  return usable.includes(latest) ? latest : null;
}

/** Whether `active` must fall back to base: only under a project that does not offer it. */
export function mustFallBackToBase(active: string, envs: string[], projectId: string | null | undefined): boolean {
  // Outside a project the list is the workspace's, not the project's: resetting
  // there undid a valid choice as soon as the user changed page.
  return Boolean(projectId) && active !== "base" && !envs.includes(active);
}
