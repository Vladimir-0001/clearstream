// Upload an .ipa to App Store Connect with Apple's Build Uploads API (WWDC25), authenticated by the App Store
// Connect API key from the environment (EXPO_ASC_API_KEY_PATH, EXPO_ASC_KEY_ID, EXPO_ASC_ISSUER_ID). Prints no IDs.
// Usage: node asc-upload.mjs IPA APP_ID VERSION BUILD [--check-only]
import { readFileSync, statSync, openSync, readSync, closeSync } from "node:fs";
import { basename } from "node:path";
import { sign } from "node:crypto";

const [ipa, appId, version, build] = process.argv.slice(2);
const checkOnly = process.argv.includes("--check-only");
const {
  EXPO_ASC_API_KEY_PATH: keyPath,
  EXPO_ASC_KEY_ID: kid,
  EXPO_ASC_ISSUER_ID: iss,
} = process.env;
if (!keyPath || !kid || !iss || !appId || !version || !build) {
  console.error("missing key env or arguments");
  process.exit(2);
}
const pem = readFileSync(keyPath, "utf8");
const b64 = (x) => Buffer.from(x).toString("base64url");
const jwt = () => {
  const now = Math.floor(Date.now() / 1000);
  const head = b64(JSON.stringify({ alg: "ES256", kid, typ: "JWT" }));
  const body = b64(
    JSON.stringify({
      iss,
      iat: now - 30,
      exp: now + 15 * 60,
      aud: "appstoreconnect-v1",
    }),
  );
  const sig = sign("sha256", Buffer.from(`${head}.${body}`), {
    key: pem,
    dsaEncoding: "ieee-p1363",
  });
  return `${head}.${body}.${b64(sig)}`;
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function api(method, path, body) {
  for (let attempt = 1; ; attempt++) {
    const res = await fetch("https://api.appstoreconnect.apple.com" + path, {
      method,
      headers: {
        Authorization: `Bearer ${jwt()}`,
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    const text = await res.text();
    if (res.ok) return text ? JSON.parse(text) : {};
    const errs = (() => {
      try {
        return JSON.parse(text).errors || [];
      } catch {
        return [];
      }
    })().map(
      (e) =>
        `${e.status} ${e.code}: ${e.title}${e.detail ? " – " + e.detail : ""}`,
    );
    if (res.status === 401 && attempt < 6) {
      await sleep(4000);
      continue;
    }
    throw new Error(
      `${method} ${path.split("?")[0].replace(/\/\d+|\/[0-9a-f-]{36}/g, "/<id>")} -> ${res.status} ${errs.join("; ")}`,
    );
  }
}
const buildState = async () => {
  const r = await api(
    "GET",
    `/v1/builds?filter[app]=${appId}&filter[version]=${encodeURIComponent(build)}&limit=1`,
  );
  const b = r.data?.[0];
  return b
    ? {
        processingState: b.attributes.processingState,
        uploadedDate: b.attributes.uploadedDate,
        expirationDate: b.attributes.expirationDate,
        expired: b.attributes.expired,
      }
    : null;
};

const existing = await buildState();
console.log(
  "build already in App Store Connect:",
  existing ? JSON.stringify(existing) : "no",
);
if (checkOnly || existing) process.exit(0);

const size = statSync(ipa).size;
const bu = await api("POST", "/v1/buildUploads", {
  data: {
    type: "buildUploads",
    attributes: {
      cfBundleShortVersionString: version,
      cfBundleVersion: build,
      platform: "IOS",
    },
    relationships: { app: { data: { type: "apps", id: String(appId) } } },
  },
});
const buId = bu.data.id;
console.log("build upload created");
const file = await api("POST", "/v1/buildUploadFiles", {
  data: {
    type: "buildUploadFiles",
    attributes: {
      assetType: "ASSET",
      fileName: basename(ipa),
      fileSize: size,
      uti: "com.apple.ipa",
    },
    relationships: {
      buildUpload: { data: { type: "buildUploads", id: buId } },
    },
  },
});
const ops = file.data.attributes.uploadOperations || [];
console.log(`uploading ${size} bytes in ${ops.length} part(s)`);
const fd = openSync(ipa, "r");
for (const [i, op] of ops.entries()) {
  const buf = Buffer.alloc(op.length);
  readSync(fd, buf, 0, op.length, op.offset);
  const headers = Object.fromEntries(
    (op.requestHeaders || []).map((h) => [h.name, h.value]),
  );
  for (let attempt = 1; ; attempt++) {
    const res = await fetch(op.url, {
      method: op.method || "PUT",
      headers,
      body: buf,
    });
    if (res.status < 300) break;
    if (attempt >= 3)
      throw new Error(`part ${i + 1} failed: HTTP ${res.status}`);
    await sleep(3000);
  }
}
closeSync(fd);
await api("PATCH", `/v1/buildUploadFiles/${file.data.id}`, {
  data: {
    type: "buildUploadFiles",
    id: file.data.id,
    attributes: { uploaded: true },
  },
});
console.log("upload committed");
for (let i = 0; i < 40; i++) {
  await sleep(15000);
  const up = await api("GET", `/v1/buildUploads/${buId}`).catch((e) => ({
    err: e.message,
  }));
  const st = up.data?.attributes?.state ?? up.err;
  const b = await buildState().catch(() => null);
  console.log(
    new Date().toISOString(),
    "upload state:",
    JSON.stringify(st),
    "build:",
    b ? JSON.stringify(b) : "not yet listed",
  );
  if (b && ["VALID", "INVALID", "FAILED"].includes(b.processingState)) break;
  if (typeof st === "string" && /FAILED/.test(st)) break;
  if (st && typeof st === "object" && /FAILED/.test(JSON.stringify(st))) break;
}
