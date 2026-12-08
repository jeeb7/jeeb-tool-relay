// Unit tests for the word filter and IP keying in src/index.js, run in plain node (no wrangler):
//
//     node test/filter_unit.mjs          (also run by test/test_relay.py)
//
// index.js only exports the Worker, so the helper functions are cut out of the source between
// marker comments and loaded as a module. Exit code 0 = all passed.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const src = readFileSync(fileURLToPath(new URL("../src/index.js", import.meta.url)), "utf8");
const cutOut = (from, to) => {
  const a = src.indexOf(from);
  const b = src.indexOf(to, a);
  if (a < 0 || b < 0) throw new Error(`marker not found: ${from} / ${to}`);
  return src.slice(a, b);
};
const code =
  cutOut("// How matching works", "// ---------- cleanup") +
  cutOut("// Rate-limit key for the caller's address", "// Truncate by code points") +
  "\nexport { buildFilter, maskWords, noHeading, clientIp, ipv6Prefix64 };\n";
const { buildFilter, maskWords, noHeading, clientIp } = await import(
  "data:text/javascript;base64," + Buffer.from(code).toString("base64")
);

let passed = 0;
const failed = [];
function check(name, cond, info = "") {
  console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : `  -> ${JSON.stringify(info)}`));
  if (cond) passed++;
  else failed.push(name);
}
function same(name, got, want) {
  check(name, got === want, { got, want });
}

const f = buildFilter(["bad", "foo bar", "zonk", "ass", "tit", "tits", "boob", "ez", "kill", "x"]);
const m = (s) => maskWords(s, f);

// --- matching that must keep working
same("whole word, case, repeats, leet, phrase", m("this is bad, BAAAD b@d badge abad Foo  Bar zonk!"),
  "this is ###, ##### ### badge abad ######## ####!");
same("leet inside doubled letters", m("a$s 4ss ass a55 k1ll ki11"), "### ### ### ### #### ####");
same("phrase with _ . or nothing between", m("foo_bar foo.bar foobar"), "####### ####### ######");
same("punctuation after a word", m("bad! bad? (bad)"), "###! ###? (###)");

// --- false positives (numbers, shorter words)
same("all-digit numbers are not masked", m("I have 455 coins and 4555 gems, area 717, 7175, room 8008, 32, 332"),
  "I have 455 coins and 4555 gems, area 717, 7175, room 8008, 32, 332");
same("a single letter where the word has a double is not a match", m("as I said, bob, kil"), "as I said, bob, kil");
same("other words untouched", m("badge abad zonked assume title"), "badge abad zonked assume title");

// --- bypasses with invisible characters, markdown, look-alike letters
for (const [label, s] of [
  ["zero-width space", "b​ad"],
  ["zero-width non-joiner", "b‌ad"],
  ["zero-width joiner", "b‍ad"],
  ["word joiner", "b⁠ad"],
  ["BOM", "b﻿ad"],
  ["soft hyphen", "b­ad"],
  ["combining grapheme joiner", "b͏ad"],
  ["spoiler", "b||a||d"],
  ["bold", "**b**ad"],
  ["italic underscores", "__b__ad"],
  ["strike", "b~~a~~d"],
  ["inline code", "b`a`d"],
  ["backslash", "b\\ad"],
]) {
  const out = m(`x1 ${s} y`);
  check(`${label} doesn't hide the word`, !/[bad]/.test(out.slice(3, -2)) && out.includes("#"), out);
}
same("fullwidth letters", m("ｂａｄ"), "###");
same("math bold letters", m("𝐛𝐚𝐝"), "###");
same("accents", m("bád"), "###");
same("emoji next to word", m("😀bad😀"), "😀###😀");
same("masked text keeps the surrounding markdown", m("**b**ad"), "**#####");

// --- Discord markdown created by masking
same("masked start '###' is escaped", noHeading("### idea", "bad idea"), "\\### idea");
same("masked '-#' (subtext) is escaped", noHeading(m("-x hi"), "-x hi"), "-\\# hi");
same("user-typed '#' left alone", noHeading("# hi", "# hi"), "# hi");

// --- speed: hostile input that made the old regex backtrack for seconds
const hostile = [
  "k" + "1".repeat(199) + "x",
  "1".repeat(200) + "x",
  "1!".repeat(100),
  "l1".repeat(100),
  "il".repeat(100),
  "b" + "a@4".repeat(66),
  "x".repeat(199) + "!",
];
for (const w of ["kill", "killing", "willie", "chilli", "lilli", "lili", "illil", "lillililillilil"]) {
  const g = buildFilter([w]);
  let worst = 0;
  for (const t of hostile) {
    maskWords(t, g); // warm up
    const t0 = performance.now();
    for (let i = 0; i < 20; i++) maskWords(t, g);
    worst = Math.max(worst, (performance.now() - t0) / 20);
  }
  check(`'${w}' on 200 hostile chars under 2ms (worst ${worst.toFixed(3)}ms)`, worst < 2, worst);
}
const big = buildFilter(Array.from({ length: 500 }, (_, i) => `w${i.toString(36)}ord${i}`).concat(["killing", "lilli"]));
let worst = 0;
for (const t of hostile.concat(["hello there, this is an ordinary message ".repeat(5).slice(0, 200)])) {
  maskWords(t, big);
  const t0 = performance.now();
  for (let i = 0; i < 20; i++) maskWords(t, big);
  worst = Math.max(worst, (performance.now() - t0) / 20);
}
check(`500-word filter on 200 chars under 2ms (worst ${worst.toFixed(3)}ms)`, worst < 2, worst);

// --- IP keys
const ip = (h) => clientIp({ headers: new Headers(h === null ? {} : { "cf-connecting-ip": h }) });
same("no header -> no IP key", ip(null), "");
same("IPv4 kept as /32", ip("203.0.113.7"), "ip:203.0.113.7");
same("IPv6 keyed by /64", ip("2001:db8:1:2:aaaa:bbbb:cccc:dddd"), "ip:2001:db8:1:2::/64");
same("same /64, other address, same key", ip("2001:0DB8:0001:0002::1"), "ip:2001:db8:1:2::/64");
same("compressed prefix expanded", ip("2001:db8::5"), "ip:2001:db8:0:0::/64");
same("other /64 -> other key", ip("2001:db8:1:3::1"), "ip:2001:db8:1:3::/64");
same("IPv4-mapped IPv6 -> its IPv4", ip("::FFFF:1.2.3.4"), "ip:1.2.3.4");
same("unparsable IPv6 kept as is", ip("2001:db8:::1"), "ip:2001:db8:::1");

console.log(`\n${passed} passed, ${failed.length} failed`);
if (failed.length) console.log("FAILED:", failed);
process.exit(failed.length ? 1 : 0);
