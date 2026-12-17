const crypto = require("crypto");
const fs = require("fs");

function derLen(n) {
  if (n < 0x80) return Buffer.from([n]);
  const bytes = [];
  while (n > 0) { bytes.unshift(n & 0xff); n >>= 8; }
  return Buffer.from([0x80 | bytes.length, ...bytes]);
}
function tlv(tag, content) {
  return Buffer.concat([Buffer.from([tag]), derLen(content.length), content]);
}
function seq(...items) { return tlv(0x30, Buffer.concat(items)); }
function set(...items) { return tlv(0x31, Buffer.concat(items)); }
function int(value) {
  let hex = value.toString(16);
  if (hex.length % 2) hex = "0" + hex;
  let buf = Buffer.from(hex, "hex");
  if (buf[0] & 0x80) buf = Buffer.concat([Buffer.from([0]), buf]);
  return tlv(0x02, buf);
}
function oid(str) {
  const parts = str.split(".").map(Number);
  const out = [40 * parts[0] + parts[1]];
  for (const part of parts.slice(2)) {
    const enc = [];
    let v = part;
    enc.unshift(v & 0x7f);
    v >>= 7;
    while (v > 0) { enc.unshift((v & 0x7f) | 0x80); v >>= 7; }
    out.push(...enc);
  }
  return tlv(0x06, Buffer.from(out));
}
function utf8(s) { return tlv(0x0c, Buffer.from(s, "utf8")); }
function utctime(date) {
  const pad = (x) => String(x).padStart(2, "0");
  const s = `${pad(date.getUTCFullYear() % 100)}${pad(date.getUTCMonth() + 1)}${pad(date.getUTCDate())}${pad(date.getUTCHours())}${pad(date.getUTCMinutes())}${pad(date.getUTCSeconds())}Z`;
  return tlv(0x17, Buffer.from(s, "ascii"));
}
function bitString(buf) { return tlv(0x03, Buffer.concat([Buffer.from([0]), buf])); }
function ctx(tag, content) { return tlv(0xa0 + tag, content); }
function octet(buf) { return tlv(0x04, buf); }
function algId() { return seq(oid("1.2.840.113549.1.1.11"), tlv(0x05, Buffer.alloc(0))); }
function name(cn) {
  return seq(
    set(seq(oid("2.5.4.3"), utf8(cn))),
    set(seq(oid("2.5.4.10"), utf8("Library FEAT-04 local test"))),
  );
}

const keyPair = crypto.generateKeyPairSync("rsa", {
  modulusLength: 2048,
  publicKeyEncoding: { type: "spki", format: "der" },
  privateKeyEncoding: { type: "pkcs8", format: "pem" },
});
const now = new Date();
const notBefore = new Date(now.getTime() - 24 * 3600 * 1000);
const notAfter = new Date(now.getTime() + 7 * 24 * 3600 * 1000);
const serial = crypto.randomBytes(16);
serial[0] &= 0x7f;
const san = seq(
  tlv(0x82, Buffer.from("localhost", "ascii")),
  tlv(0x87, Buffer.from([127, 0, 0, 1])),
);
const extensions = ctx(3, seq(
  seq(oid("2.5.29.17"), octet(san)),
  seq(oid("2.5.29.19"), tlv(0x01, Buffer.from([0xff])), octet(seq())),
  seq(oid("2.5.29.15"), tlv(0x01, Buffer.from([0xff])), octet(Buffer.from([0x03, 0x02, 0x05, 0xa0]))),
));
const tbs = seq(
  ctx(0, int(2)),
  tlv(0x02, serial),
  algId(),
  name("localhost"),
  seq(utctime(notBefore), utctime(notAfter)),
  name("localhost"),
  keyPair.publicKey,
  extensions,
);
const sig = crypto.sign("sha256", tbs, keyPair.privateKey);
const cert = seq(tbs, algId(), bitString(sig));
function pem(label, der) {
  const b64 = der.toString("base64").match(/.{1,64}/g).join("\n");
  return `-----BEGIN ${label}-----\n${b64}\n-----END ${label}-----\n`;
}
fs.writeFileSync(process.argv[2], pem("CERTIFICATE", cert));
fs.writeFileSync(process.argv[3], keyPair.privateKey);
