#!/usr/bin/env node
// Writes psl.js, the Public Suffix List (https://publicsuffix.org/list/) in
// the short form background.js reads: one space between rules, names in
// their xn-- form, the way a page's address gives them.
//
//   node make-psl.mjs [public_suffix_list.dat]
//
// With no file it downloads the current list. Run it now and then, and
// commit psl.js: the extension never fetches the list itself.
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { domainToASCII, fileURLToPath } from "node:url";

const URL_ = "https://publicsuffix.org/list/public_suffix_list.dat";

/** The list's rules, short: "!" for an exception, "*." for a wildcard. */
export function rulesOf(text) {
  const rules = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim().split(/\s/)[0];
    if (!line || line.startsWith("//")) continue;
    const ex = line.startsWith("!");
    const name = (ex ? line.slice(1) : line)
      .split(".")
      .map((label) => (label === "*" ? "*" : domainToASCII(label) || label))
      .join(".")
      .toLowerCase();
    rules.push((ex ? "!" : "") + name);
  }
  return rules;
}

const main = async () => {
  const file = process.argv[2];
  const text = file ? readFileSync(file, "utf8") : await (await fetch(URL_)).text();
  const rules = rulesOf(text);
  if (rules.length < 5000) throw new Error(`Only ${rules.length} rules: not the whole list`);
  const out = join(dirname(fileURLToPath(import.meta.url)), "psl.js");
  writeFileSync(
    out,
    "// The Public Suffix List (https://publicsuffix.org/list/), Mozilla Public\n" +
      "// License 2.0 (https://mozilla.org/MPL/2.0/). Made by make-psl.mjs; don't\n" +
      "// edit by hand. background.js reads it to tell which site a host is.\n" +
      `globalThis.OE_PSL = ${JSON.stringify(rules.join(" "))};\n`,
  );
  console.log(`psl.js: ${rules.length} rules`);
};

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) await main();
