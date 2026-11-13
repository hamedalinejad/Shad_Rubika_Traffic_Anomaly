const fs = require('fs');
fs.copyFileSync('server.py', 'dist/server.py');
fs.cpSync('dashboard_api', 'dist/dashboard_api', { recursive: true });
console.log('copied server.py and dashboard_api/ -> dist/');

const sourceDashboardFiles = [
  'grafana-mci-dcn.json',
  'grafana-mci-wan.json',
  'grafana-rubika.json',
  'grafana-keyhan-users.json',
];
const sourceDashboardDir = 'dist/_server-assets/source-dashboards';
fs.mkdirSync(sourceDashboardDir, { recursive: true });
for (const name of sourceDashboardFiles) {
  const source = `../Other-Data/${name}`;
  if (!fs.existsSync(source)) throw new Error(`Required Grafana source dashboard is missing: ${source}`);
  fs.copyFileSync(source, `${sourceDashboardDir}/${name}`);
}
console.log(`copied ${sourceDashboardFiles.length} Grafana source dashboards -> ${sourceDashboardDir}/`);
