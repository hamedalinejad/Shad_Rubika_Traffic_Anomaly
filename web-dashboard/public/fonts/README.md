# Optional offline font asset

The dashboard is styled to prefer **Inter Variable** for clearer numbers, labels, and dense NOC tables, while retaining system-font fallbacks.

To enable Inter completely offline:

1. On a machine with internet access, download the official Inter Variable WOFF2 web font from the Inter project repository:
   https://github.com/rsms/inter/tree/master/docs/font-files
2. Copy the variable WOFF2 font file into this directory and name it exactly:
   `InterVariable.woff2`
3. Rebuild the dashboard:
   ```powershell
   cd .\web-dashboard
   npm run build
   ```
4. Transfer the rebuilt `web-dashboard/dist/` contents to the offline server as described in `web-dashboard/README.md`.

The CSS expects `/fonts/InterVariable.woff2`. If the file is not present, the UI safely falls back to Segoe UI Variable, Aptos, Segoe UI, or the operating system's default sans-serif font. No external CDN is used, so the dashboard never needs internet access at runtime.
