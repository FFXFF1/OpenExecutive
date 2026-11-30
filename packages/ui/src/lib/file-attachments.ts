// Mirror the backend's `_MAX_FILES_PER_TURN` / `_MAX_BYTES_PER_FILE`. Kept
// in sync manually; a mismatch only costs an extra round-trip + the user
// sees the server's 413 message, so no correctness risk.
export const MAX_FILES_PER_TURN = 5;
export const MAX_BYTES_PER_FILE = 20 * 1024 * 1024;

export interface FileSelection<T> {
  files: T[];
  rejected: string[];
  // How many were left out because the message already had the most files.
  capped?: number;
}

type AttachmentFile = {
  name: string;
  size: number;
};

export function mergePickedFiles<T extends AttachmentFile>(
  current: readonly T[],
  picked: readonly T[],
): FileSelection<T> {
  const files = [...current];
  const rejected: string[] = [];
  let capped = 0;

  for (const file of picked) {
    if (file.size > MAX_BYTES_PER_FILE) {
      const maxSizeMb = MAX_BYTES_PER_FILE / (1024 * 1024);
      rejected.push(`${file.name} is too large (max ${maxSizeMb} MB)`);
      continue;
    }
    if (files.some((existing) => existing.name === file.name && existing.size === file.size)) {
      continue;
    }
    if (files.length >= MAX_FILES_PER_TURN) {
      capped += 1;
      continue;
    }
    files.push(file);
  }

  return { files, rejected, capped };
}

// What the chat's file picker takes (its `accept`), so a file dropped or
// pasted in is held to the same list as one picked.
export const ACCEPTED_FILE_TYPES =
  "image/png,image/jpeg,image/gif,image/webp,.pdf,.docx,.doc,.xlsx,.xlsm,.txt,.md,.csv";

type TypedFile = AttachmentFile & { type: string };

export function isAcceptedFile(file: TypedFile): boolean {
  const name = file.name.toLowerCase();
  return ACCEPTED_FILE_TYPES.split(",").some((kind) =>
    kind.startsWith(".") ? name.endsWith(kind) : file.type === kind,
  );
}

// Whether a drag carries files (not text or a link being dragged about).
export function dragHasFiles(types: readonly string[] | DOMStringList | null | undefined): boolean {
  return Array.from(types ?? []).includes("Files");
}

// The files a drop or a paste brings, split into the ones the chat takes and
// a line for each it doesn't. A paste that also carries plain text (a cell
// copied from a spreadsheet comes with its picture) is the text, so it
// brings no files and the paste goes ahead as usual.
export function filesFromTransfer<T extends TypedFile>(
  files: readonly T[],
  types: readonly string[] | DOMStringList,
  { paste = false }: { paste?: boolean } = {},
): FileSelection<T> {
  if (paste && Array.from(types).includes("text/plain")) return { files: [], rejected: [] };
  const taken: T[] = [];
  const rejected: string[] = [];
  for (const file of files) {
    if (isAcceptedFile(file)) taken.push(file);
    else rejected.push(`${file.name || "That file"} isn't a kind of file I can read.`);
  }
  return { files: taken, rejected };
}
