import * as esbuild from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

const outDir = path.join(__dirname, 'dist');
fs.mkdirSync(outDir, { recursive: true });
const bundle = await esbuild.build({
  entryPoints: {
    dashboard: path.join(__dirname, 'src/app.ts'),
    chatgpt: path.join(__dirname, 'src/chatgpt.ts'),
  },
  outdir: outDir,
  bundle: true,
  minify: true,
  format: 'esm',
  target: ['es2022'],
  write: false,
});

const cssCode = fs.readFileSync(path.join(__dirname, 'src/styles.css'), 'utf8');

for (const file of bundle.outputFiles) {
  // Escape closing script tags inside bundled string literals.
  const safeJs = file.text.replace(/<\/script>/gi, '<\\/script>');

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

  const outPath = path.join(outDir, path.basename(file.path, '.js') + '.html');
  fs.writeFileSync(outPath, html, 'utf8');
  console.log(`Built single-file MCP App: ${outPath} (${(Buffer.byteLength(html) / 1024).toFixed(1)} KiB)`);
}
