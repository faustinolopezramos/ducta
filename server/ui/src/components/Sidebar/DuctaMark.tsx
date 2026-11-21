/**
 * The Ducta mark, "Confluencia": two sources merge into one conduit and leave
 * as the melon dot, the certified output. Same drawing as
 * docs/img/ducta-logo.svg and public/favicon.svg.
 * The first source takes the container's colour (currentColor: on the petrol
 * rail that is --rail-logo, the cyan of the mark); the second takes
 * --rail-logo-2, a paler cyan, so the two sources read as two.
 */
export function DuctaMark({ size = 24 }: { size?: number }) {
  return (
    <svg viewBox="0 0 120 120" width={size} height={size} aria-hidden="true" focusable="false">
      <g fill="none" strokeWidth="14" strokeLinecap="round">
        <path d="M22 30 C52 30 50 60 76 60" stroke="currentColor" />
        <path d="M22 90 C52 90 50 60 76 60" stroke="var(--rail-logo-2)" />
      </g>
      <circle cx="22" cy="30" r="10" fill="currentColor" />
      <circle cx="22" cy="90" r="10" fill="var(--rail-logo-2)" />
      <circle cx="97" cy="60" r="13" fill="var(--brand)" />
    </svg>
  );
}
