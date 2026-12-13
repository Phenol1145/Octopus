import * as esbuild from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

const bundle = await esbuild.build({
  entryPoints: [path.join(__dirname, 'src/app.ts')],
  bundle: true,
  minify: true,
  format: 'esm',
  target: ['es2022'],
  write: false,
});

const jsCode = bundle.outputFiles[0].text;
const cssCode = fs.readFileSync(path.join(__dirname, 'src/styles.css'), 'utf8');

// Escape closing script tag if present inside bundled string literals
const safeJs = jsCode.replace(/<\/script>/gi, '<\\/script>');

const html = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Octopus Cloud Compute</title>
  <style>${cssCode}</style>
</head>
<body>
  <div id="app"></div>
  <script type="module">${safeJs}</script>
</body>
</html>`;

const outDir = path.join(__dirname, 'dist');
fs.mkdirSync(outDir, { recursive: true });
const outPath = path.join(outDir, 'dashboard.html');
fs.writeFileSync(outPath, html, 'utf8');
console.log(`Built single-file MCP App: ${outPath} (${(Buffer.byteLength(html) / 1024).toFixed(1)} KiB)`);
