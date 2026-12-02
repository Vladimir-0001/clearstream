// Sideload the built channel to a Roku in Developer Mode, or take a screenshot of it (roku-deploy).
//   ROKU_HOST=192.168.1.50 ROKU_PASSWORD_FILE=~/.roku-dev-password node scripts/device.mjs deploy
//   ROKU_HOST=192.168.1.50 ROKU_PASSWORD_FILE=~/.roku-dev-password node scripts/device.mjs screenshot out/shots
// Run scripts/build.sh first. The password is the one chosen when enabling Developer Mode (user "rokudev");
// keep it in a file outside the repo.
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";

const tools = process.env.ROKU_TOOLS || join(homedir(), ".cache/clearstream-apps/roku/tools");
const { rokuDeploy } = createRequire(join(tools, "package.json"))("roku-deploy");
const host = process.env.ROKU_HOST;
const file = (process.env.ROKU_PASSWORD_FILE || "").replace(/^~/, homedir());
if (!host || !file) throw new Error("Set ROKU_HOST and ROKU_PASSWORD_FILE");
const password = readFileSync(file, "utf8").trim();
const root = resolve(new URL("..", import.meta.url).pathname);
const [command, outDir = join(root, "out/shots")] = process.argv.slice(2);

if (command === "deploy") {
  // Uploads out/clearstream-roku.zip via the device's development installer (replaces the dev channel).
  await rokuDeploy.publish({ host, password, outDir: join(root, "out"), outFile: "clearstream-roku.zip", failOnCompileError: true });
  console.log(`Installed on ${host}. It starts at once; find it under "dev" on the Roku home screen.`);
} else if (command === "screenshot") {
  const path = await rokuDeploy.takeScreenshot({ host, password, outDir });
  console.log(`Saved ${path}`);
} else {
  console.error("usage: device.mjs deploy | screenshot [outDir]");
  process.exit(2);
}
