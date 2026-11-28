// The small "Beta" tag beside a feature that is still new: its main-menu
// entry (a `beta` destination in navConfig) and its page title. One style
// everywhere, kept quiet so it reads as a note, not a warning.
export function BetaTag({ className = "" }: { className?: string }) {
  return (
    <span
      className={`inline-flex items-center shrink-0 rounded-full border border-line px-1.5 py-px text-[10px] font-semibold uppercase leading-4 tracking-wide text-fg-subtle ${className}`}
    >
      Beta
    </span>
  );
}
