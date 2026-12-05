import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

// Specs live at repo-root ../tests/e2e/, outside frontend/. Putting
// frontend/node_modules on NODE_PATH lets Node resolve @playwright/test
// without requiring a root node_modules junction.
const frontendDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const nodeModulesDir = path.join(frontendDir, "node_modules");
const playwrightCli = path.join(nodeModulesDir, "@playwright", "test", "cli.js");

const env = { ...process.env };
env.NODE_PATH = env.NODE_PATH
  ? `${nodeModulesDir}${path.delimiter}${env.NODE_PATH}`
  : nodeModulesDir;

const result = spawnSync(process.execPath, [playwrightCli, "test", ...process.argv.slice(2)], {
  cwd: frontendDir,
  env,
  stdio: "inherit",
});

if (result.error) {
  console.error(result.error);
  process.exit(1);
}
process.exit(result.status ?? 1);
