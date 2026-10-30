const fs = require('fs');
fs.copyFileSync('server.py', 'dist/server.py');
fs.cpSync('dashboard_api', 'dist/dashboard_api', { recursive: true });
console.log('copied server.py and dashboard_api/ -> dist/');
