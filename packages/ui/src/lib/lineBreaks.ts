// A line break the Executive writes inside a paragraph shows as a line break,
// as in an email: an email it previews (From, To and Subject on their own
// lines, a two-line signature) reads as it will be sent. Plain Markdown turns
// it into a space, so a preview's lines ran together and people asked for a
// break that was already there.
//
// A remark plugin: each text node with a newline is split around a "break"
// node. Code (fenced or inline) is not a text node, so it keeps its lines as
// they are.

interface MdNode {
  type: string;
  value?: string;
  children?: MdNode[];
}

function split(node: MdNode): void {
  if (!node.children) return;
  const out: MdNode[] = [];
  for (const child of node.children) {
    if (child.type === "text" && typeof child.value === "string" && child.value.includes("\n")) {
      child.value.split(/\r?\n/).forEach((part, i) => {
        if (i > 0) out.push({ type: "break" });
        if (part) out.push({ type: "text", value: part });
      });
    } else {
      split(child);
      out.push(child);
    }
  }
  node.children = out;
}

export function remarkLineBreaks() {
  return (tree: MdNode) => {
    split(tree);
  };
}
