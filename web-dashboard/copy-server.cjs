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
fs.cpSync(apiSource, path.join(distDir, "dashboard_api"), { recursive: true });

// Keep the chart-library attribution and its Apache license alongside the
// built dashboard when the frontend is packaged for deployment.
const noticeSource = path.join(projectRoot, "THIRD_PARTY_NOTICES.md");
const apacheLicenseSource = path.join(webDir, "licenses", "Apache-2.0.txt");
if (!fs.existsSync(noticeSource) || !fs.existsSync(apacheLicenseSource)) {
  throw new Error("Third-party chart attribution notice or Apache license is missing.");
}
fs.copyFileSync(noticeSource, path.join(distDir, "THIRD_PARTY_NOTICES.md"));
const licenseOutputDir = path.join(distDir, "licenses");
fs.mkdirSync(licenseOutputDir, { recursive: true });
fs.copyFileSync(apacheLicenseSource, path.join(licenseOutputDir, "Apache-2.0.txt"));

const sourceDashboardFiles = [
  "grafana-mci-dcn.json",
  "grafana-mci-wan.json",
  "grafana-rubika.json",
  "grafana-keyhan-users.json",
];
const sourceDashboardRoot = path.join(projectRoot, "Other-Data");
const sourceDashboardDir = path.join(distDir, "_server-assets", "source-dashboards");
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
