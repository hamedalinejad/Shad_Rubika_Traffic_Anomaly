const fs = require("node:fs");
const path = require("node:path");

// Resolve all inputs from this script, never from the shell's current directory.
const webDir = __dirname;
const projectRoot = path.resolve(webDir, "..");
const distDir = path.join(webDir, "dist");
const serverSource = path.join(webDir, "server.py");
const apiSource = path.join(webDir, "dashboard_api");

if (!fs.existsSync(serverSource)) throw new Error(`Dashboard server source is missing: ${serverSource}`);
if (!fs.existsSync(apiSource)) throw new Error(`Dashboard API package is missing: ${apiSource}`);
if (!fs.existsSync(path.join(distDir, "index.html"))) throw new Error(`Vite output is missing: ${path.join(distDir, "index.html")}`);

fs.copyFileSync(serverSource, path.join(distDir, "server.py"));
const distApi = path.join(distDir, "dashboard_api");
// Replace the packaged API as a whole so removed/renamed source modules cannot
// survive as stale copies. Python bytecode caches are never deployment assets.
fs.rmSync(distApi, { recursive: true, force: true });
fs.cpSync(apiSource, distApi, {
  recursive: true,
  filter(source) {
    const relative = path.relative(apiSource, source);
    return !relative.split(path.sep).includes("__pycache__") && !relative.endsWith(".pyc");
  },
});

const sourceDashboardFiles = [
  "grafana-mci-dcn.json",
  "grafana-mci-wan.json",
  "grafana-rubika.json",
  "grafana-keyhan-users.json",
];
const sourceDashboardRoot = path.join(projectRoot, "Other-Data");
const sourceDashboardDir = path.join(distDir, "_server-assets", "source-dashboards");
fs.rmSync(sourceDashboardDir, { recursive: true, force: true });
fs.mkdirSync(sourceDashboardDir, { recursive: true });
for (const name of sourceDashboardFiles) {
  const source = path.join(sourceDashboardRoot, name);
  if (!fs.existsSync(source)) throw new Error(`Required Grafana source dashboard is missing: ${source}`);
  const parsed = JSON.parse(fs.readFileSync(source, "utf8"));
  if (!parsed || typeof parsed !== "object" || !parsed.spec || !parsed.spec.elements) {
    throw new Error(`Grafana source dashboard has an invalid dashboard structure: ${source}`);
  }
  fs.copyFileSync(source, path.join(sourceDashboardDir, name));
}
console.log(`Packaged server API and ${sourceDashboardFiles.length} validated Grafana source dashboards into ${distDir}`);
