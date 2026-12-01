// A line break inside a paragraph of a chat reply shows as one
// (lib/lineBreaks.ts), so an email preview reads as it will be sent.
import assert from "node:assert/strict";
import test from "node:test";
import { remarkLineBreaks } from "../src/lib/lineBreaks.ts";

const para = (...children) => ({ type: "root", children: [{ type: "paragraph", children }] });

test("a newline in a paragraph becomes a break", () => {
  const tree = para({ type: "text", value: "Open Executive\nHead of Marketing, Foreact Labs" });
  remarkLineBreaks()(tree);
  assert.deepEqual(tree.children[0].children, [
    { type: "text", value: "Open Executive" },
    { type: "break" },
    { type: "text", value: "Head of Marketing, Foreact Labs" },
  ]);
});

test("inside emphasis too, and code keeps its lines", () => {
  const code = { type: "code", value: "a\nb" };
  const tree = {
    type: "root",
    children: [para({ type: "strong", children: [{ type: "text", value: "From:\nTo:" }] }).children[0], code],
  };
  remarkLineBreaks()(tree);
  assert.deepEqual(tree.children[0].children[0].children.map((n) => n.type), ["text", "break", "text"]);
  assert.equal(tree.children[1].value, "a\nb");
});

test("text without a newline is left as it is", () => {
  const tree = para({ type: "text", value: "one line" });
  remarkLineBreaks()(tree);
  assert.deepEqual(tree.children[0].children, [{ type: "text", value: "one line" }]);
});
