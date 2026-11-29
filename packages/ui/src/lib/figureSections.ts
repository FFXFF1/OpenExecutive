// Memory → What it worked out: figures sorted into Work and Personal
// (memory.worked_out `life`). A figure from before the two had no part of
// life and counts as Work.

export type FigureLife = "work" | "personal";

export interface FigureSection<T> {
  life: FigureLife;
  title: string;
  figures: T[];
}

export function lifeOf(f: { life?: string | null }): FigureLife {
  return f.life === "personal" ? "personal" : "work";
}

/** Work first, then Personal, each in the order given; an empty one is left out. */
export function figureSections<T extends { life?: string | null }>(figures: T[]): FigureSection<T>[] {
  const sections: FigureSection<T>[] = [
    { life: "work", title: "Work", figures: figures.filter((f) => lifeOf(f) === "work") },
    { life: "personal", title: "Personal", figures: figures.filter((f) => lifeOf(f) === "personal") },
  ];
  return sections.filter((s) => s.figures.length > 0);
}

/** The button that moves a figure to the other section. */
export function moveLabel(f: { life?: string | null }): string {
  return lifeOf(f) === "personal" ? "Move to Work" : "Move to Personal";
}
